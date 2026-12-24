# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import dataclasses
import datetime
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from recipe_engine import recipe_api

if TYPE_CHECKING:
    from . import DEPS


@dataclasses.dataclass(frozen=True)
class Tag:
    name: str
    commit_sha: str
    version: tuple[int, int, int]


@dataclasses.dataclass(frozen=True)
class TagBakingResult:
    baked_tag: Tag | None
    latest_tag: Tag


class BakingDelayApi(recipe_api.RecipeApi):
    """Encapsulates GCS-ledger-based baking delay checks.

    A "baking delay" is a mandatory stabilization window that commits must remain
    present in public branches before they are eligible to be rolled into
    downstream trees. This mitigates the risk of importing unstable revisions,
    regressions, or zero-day vulnerabilities from third-party sources.

    To prevent the use of easily forgeable Git commit timestamps (which can be
    backdated by authors), this module enforces delays using a trusted ledger on
    Google Cloud Storage (GCS).

    Mechanism:
    - Sentinels: When a commit is first seen by our rollers, an empty file named
      after the commit SHA is uploaded to GCS. GCS automatically stamps this file
      with a trusted creation time (discovery timestamp).
    - Checks: The age of the commit is calculated as the duration between the
      GCS creation time and the current time. If it exceeds the required delay,
      the commit is considered "baked."
    - Writing: Safe "fail closed" semantics are used; only official CI builders
      write new sentinels, while local dry-runs and try-jobs operate in
      read-only mode.
    """

    m: DEPS

    BUCKET = "fuchsia-third-party-age"

    def _normalize_repo_url(self, url: str, ref: str | None = None) -> str:
        """Derives a normalized GCS path component from a repo URL and optional ref.

        Strip protocol (https://, http://).
        Strip .git suffix from path.
        Remove googlesource suffix from host.
        Join host and path with '-', replacing '/' with '-'.

        If a ref is provided, append it as a suffix to isolate its baking ledger.
        """
        url = self.m.sso.sso_to_https(url)
        if not url.startswith(("http://", "https://")):
            url = "https://" + url

        parsed = urlparse(url)
        host = parsed.netloc
        path = parsed.path.strip("/")

        path = path.removesuffix(".git")
        if not path:
            raise ValueError(f"Invalid repository URL (missing path): {url}")

        host = host.removesuffix(".googlesource.com")

        clean_ref = None
        if ref:
            if ref.startswith("refs/tags/"):
                clean_ref = ref.removeprefix("refs/tags/").strip("-_./")
            else:
                clean_ref = ref.removeprefix("refs/heads/")

        chars_to_replace = str.maketrans({"/": "-", "*": "-", " ": "-"})
        base = f"{host}-{path}".translate(chars_to_replace)
        if clean_ref:
            clean_ref = clean_ref.translate(chars_to_replace)
            base += f"/{clean_ref}"

        return base

    def _resolve_readonly(self, readonly_override: bool | None = None) -> bool:
        """Determines if the current run should be read-only on the GCS ledger.

        Enforces 'fail closed' security: only official CI runs can write.
        """
        # If we are running locally (outside of LUCI), default to read-only.
        if not self.m.buildbucket.build.builder.bucket:
            return True

        # Check if the current build is in a trusted production environment.
        # Only builders in these buckets run with the production Service Account
        # (e.g., global-integration-roller) that has write permissions to the
        # GCS baking ledger bucket.
        is_prod = (
            not self.m.buildbucket_util.is_shadowed
            and not self.m.buildbucket_util.is_dev_or_try
        )

        if not is_prod:
            return True

        # If we are in trusted production, respect the caller's explicit override
        # (allowing prod rollers to perform explicit dry-runs).
        if readonly_override is not None:
            return readonly_override

        return False

    def _is_concurrent_write_error(self, stderr: str) -> bool:
        """Checks if the GCS error indicates a concurrent write conflict."""
        # Precondition failed: occurs when using --no-clobber and the file already exists.
        if "412" in stderr or "Precondition" in stderr:
            return True

        # Retention policy block: occurs when a bucket retention policy is active
        # and we attempt to overwrite an existing file (which GCS treats as a deletion).
        if "retention policy" in stderr or "cannot be deleted, overwritten" in stderr:
            return True

        return False

    def _is_no_matches_error(self, stderr: str) -> bool:
        """Checks if the GCS error indicates that no objects matched the URL."""
        return "matched no objects" in stderr

    def _list_sentinels(self, normalized_path: str) -> dict[str, datetime.datetime]:
        """Lists existing sentinels in GCS for the given repo.

        Returns:
            A dict mapping commit SHA to its discovery time (datetime).
        """
        prefix = f"{normalized_path}/"
        try:
            objects = self.m.gcloud.storage_list(
                bucket=self.BUCKET,
                path=prefix,
                step_name=f"list sentinels for {normalized_path}",
                stderr=self.m.raw_io.output_text(add_output_log=True),
            )
        except self.m.step.StepFailure as e:
            assert e.result is not None
            stderr = e.result.stderr or ""
            if self._is_no_matches_error(stderr):
                step_result = e.result
                step_result.presentation.status = self.m.step.SUCCESS
                step_result.presentation.step_text = (
                    "No sentinels found (ledger uninitialized)"
                )
                objects = []
            else:
                raise

        sentinels = {}
        for obj in objects:
            name = obj.get("name", "")
            if not name:
                continue
            commit_sha = name.split("/")[-1]
            if not commit_sha:
                continue

            create_time_str = obj.get("create_time")
            if create_time_str:
                dt = datetime.datetime.fromisoformat(create_time_str)
                if dt.tzinfo is not None:
                    dt = dt.astimezone(datetime.UTC)
                else:
                    dt = dt.replace(tzinfo=datetime.UTC)
                sentinels[commit_sha] = dt

        return sentinels

    def _upload_sentinels(
        self,
        normalized_path: str,
        commits: Sequence[str],
        readonly_override: bool | None = None,
    ) -> None:
        """Uploads sentinels for the given commits to GCS in bulk.

        Only uploads if resolved readonly is False.
        Uses no-clobber to avoid overwriting existing sentinels.
        Gracefully handles concurrent write conflicts.
        """
        if not commits:
            return

        if self._resolve_readonly(readonly_override):
            return

        temp_dir = self.m.path.mkdtemp("sentinels")
        local_paths = []
        for commit in commits:
            local_path = temp_dir / commit
            self.m.file.write_text(f"write sentinel {commit}", local_path, "")
            local_paths.append(local_path)

        try:
            self.m.gcloud.storage_upload(
                bucket=self.BUCKET,
                src_paths=local_paths,
                dst_path=normalized_path,
                no_clobber=True,
                stderr=self.m.raw_io.output_text(add_output_log=True),
                step_name=f"upload sentinels for {normalized_path}",
            )
        except self.m.step.StepFailure as e:
            assert e.result is not None
            stderr = e.result.stderr or ""
            if self._is_concurrent_write_error(stderr):
                step_result = e.result
                step_result.presentation.status = self.m.step.WARNING
                step_result.presentation.step_text = (
                    "Some sentinels already existed (concurrent write skipped)"
                )
            else:
                raise

    def _filter_baked_commits(
        self,
        repo_url: str,
        commit_shas: Sequence[str],
        min_baking_delay_days: int,
        readonly: bool | None = None,
        ref: str | None = None,
    ) -> str | None:
        """Finds the first baked commit among commit_shas using GCS ledger.

        Assumes commit_shas is ordered by preference (e.g., newest to oldest
        chronologically for commits, or highest to lowest semver for tags).
        Breaks and returns the first (highest preference) baked commit SHA, or None.
        """
        normalized_path = self._normalize_repo_url(repo_url, ref=ref)
        sentinels = self._list_sentinels(normalized_path)

        now = self.m.time.utcnow().replace(tzinfo=datetime.UTC)
        delay = datetime.timedelta(days=min_baking_delay_days)

        baked_sha = None
        new_sentinels_to_upload = []

        for sha in commit_shas:
            if sha in sentinels:
                discovery_time = sentinels[sha]
                if now - discovery_time >= delay:
                    baked_sha = sha
                    break  # Stop iterating on first baked commit
            else:
                new_sentinels_to_upload.append(sha)

        # The helper will handle empty lists and read-only checks internally.
        # Limit sentinel uploads to the most recent 5 commits (initial seeding).
        # commit_shas is ordered by preference, so new_sentinels_to_upload is too.
        self._upload_sentinels(normalized_path, new_sentinels_to_upload[:5], readonly)

        return baked_sha

    def _get_linear_history_gitiles(
        self,
        repo_url: str,
        old_rev: str,
        head_rev: str,
        ref: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetches history from Gitiles and filters it to the first-parent chain.

        Why first-parent (linear) history is important:
        1. Target Branch Stabilization: The baking delay enforces a stabilization
           window starting from the time a change is merged into the main
           branch. Commits on side branches (feature branches, PRs) have not yet
           begun baking until they are officially rolled.
        2. Avoiding Side Branches: If a merge commit brings in many side-branch
           commits, tracing all parents would pull in those side commits. This would
           force us to check and upload sentinels for every individual commit in the
           PR history. Instead, we only track the merge commit itself which
           transitively represents all the merged changes.
        3. Efficiency: Only checking the merge commits (first-parent commits)
           significantly reduces the number of GCS ledger lookups and sentinel
           uploads compared to checking every commit in the merge history.
        """
        commits = self.m.gitiles.log(
            repo_url,
            f"{old_rev}..{head_rev}",
            step_name=f"log for {self._normalize_repo_url(repo_url, ref=ref)}",
        )
        if not commits:
            return []

        commit_map = {c.get("id"): c for c in commits if c.get("id")}
        walked_commits = []
        current = head_rev
        while current and current != old_rev:
            commit = commit_map.get(current)
            if not commit:
                break
            walked_commits.append(commit)
            parents = commit.get("parents", [])
            current = parents[0] if parents else None

        return walked_commits

    def get_newest_baked_commit(
        self,
        repo_url: str,
        old_rev: str,
        head_rev: str,
        min_baking_delay_days: int,
        readonly: bool | None = None,
        ref: str | None = None,
    ) -> str | None:
        """Returns the newest baked commit in range old_rev..head_rev.

        The old_rev will be considered "baked", regardless of its actual age.
        This is to enable the transition period from no baking delay to baking
        delay, as well as emergency overrides to support manually rolling a
        security rev.

        If there is no baked revision, we return None to indicate that there are
        no baked commits.
        """
        if old_rev == head_rev or min_baking_delay_days == 0:
            return head_rev

        walked_commits = self._get_linear_history_gitiles(
            repo_url, old_rev, head_rev, ref=ref
        )
        if not walked_commits:
            return None

        # Extract SHAs (already ordered newest to oldest from gitiles walk)
        walked_shas = [c["id"] for c in walked_commits]

        return self._filter_baked_commits(
            repo_url, walked_shas, min_baking_delay_days, readonly, ref=ref
        )

    def _parse_semver(
        self, tag_name: str, tag_prefix: str = "v"
    ) -> tuple[int, int, int] | None:
        """Parses a tag name into a (major, minor, patch) tuple strictly.

        Ignores tags with pre-releases or invalid formats.
        """
        if not tag_name.startswith(tag_prefix):  # pragma: no cover
            return None
        version_str = tag_name[len(tag_prefix) :]
        parts = version_str.split(".")
        if len(parts) != 3:
            return None
        try:
            return (int(parts[0]), int(parts[1]), int(parts[2]))
        except ValueError:
            return None

    def _fetch_remote_tags(self, repo_url: str, tag_prefix: str) -> dict[str, str]:
        """Queries remote tags and resolves them to commit SHAs (peeling annotated tags)."""
        pattern = f"refs/tags/{tag_prefix}*"
        normalized_path = self._normalize_repo_url(repo_url)

        # Run git ls-remote to get tags
        step_result = self.m.git(
            f"ls-remote tags for {normalized_path}",
            "ls-remote",
            "--tags",
            repo_url,
            pattern,
            stdout=self.m.raw_io.output_text(add_output_log=True),
        )
        output = step_result.stdout or ""

        # Parse tags: tag_name -> commit_sha
        tags = {}
        for line in output.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split("\t", 1)
            if len(parts) != 2:
                continue
            sha, ref = parts

            if not ref.startswith("refs/tags/"):
                continue

            # Annotated tags output two entries in `git ls-remote`:
            # 1. Tag object:         `<SHA_OF_TAG_OBJECT>   refs/tags/v1.0.0`
            # 2. Dereferenced commit: `<SHA_OF_COMMIT>       refs/tags/v1.0.0^{}`
            #
            # Lightweight tags only output one entry (which is already the commit):
            # 1. Commit pointer:     `<SHA_OF_COMMIT>       refs/tags/v1.0.0`
            #
            # We must resolve all tag types to their underlying commit SHA.
            # Storing the commit SHA (peeled) in the GCS ledger (instead of the tag
            # object SHA) is critical because:
            # - It allows different tags pointing to the same code to share baking status.
            # - It allows tag rollers and branch rollers (which check commit SHAs) to
            #   share the same baking delay ledger.
            tag_name = ref[len("refs/tags/") :]
            is_peeled = tag_name.endswith("^{}")
            if is_peeled:
                tag_name = tag_name[:-3]

            # If we see a peeled entry (is_peeled=True), we overwrite any existing
            # tag object SHA we might have recorded for this tag name.
            # Lightweight tags only have one entry, which we use if we haven't
            # seen a peeled entry for it yet.
            if is_peeled or tag_name not in tags:
                tags[tag_name] = sha
        return tags

    def _get_sorted_tags(self, repo_url: str, tag_prefix: str = "v") -> list[Tag]:
        """Fetches remote tags and returns them sorted by semver descending (newest first)."""
        tags = self._fetch_remote_tags(repo_url, tag_prefix)

        # Parse and sort tags by semver descending
        parsed_tags = []
        for tag_name, sha in tags.items():
            ver = self._parse_semver(tag_name, tag_prefix)
            if ver is not None:
                parsed_tags.append(Tag(name=tag_name, commit_sha=sha, version=ver))

        # Sort descending (greatest/newest semver version first)
        parsed_tags.sort(key=lambda t: t.version, reverse=True)
        return parsed_tags

    def _deduplicate_preserving_order(self, shas: Sequence[str]) -> list[str]:
        """Deduplicates a list of SHAs while preserving their original order."""
        seen = set()
        deduped = []
        for sha in shas:
            if sha not in seen:
                seen.add(sha)
                deduped.append(sha)
        return deduped

    def get_newest_baked_tag(
        self,
        repo_url: str,
        min_baking_delay_days: int,
        old_rev: str,
        tag_prefix: str = "v",
        readonly: bool | None = None,
    ) -> TagBakingResult | None:
        """Returns the TagBakingResult, or None if no tags exist.

        The old_rev will be considered "baked", regardless of its actual age.
        This is to enable the transition period from no baking delay to baking
        delay, as well as emergency overrides to support manually rolling a
        security rev.
        """
        parsed_tags = self._get_sorted_tags(repo_url, tag_prefix)
        if not parsed_tags:
            return None

        latest_tag = parsed_tags[0]

        # If delay is 0, bypass GCS and return the greatest tag immediately as baked
        if min_baking_delay_days == 0 or old_rev == latest_tag.commit_sha:
            return TagBakingResult(baked_tag=latest_tag, latest_tag=latest_tag)

        # Extract SHAs (ordered newest first)
        raw_shas = [t.commit_sha for t in parsed_tags]
        # Deduplicate while preserving semver order (highest version first)
        tag_shas = self._deduplicate_preserving_order(raw_shas)

        baked_sha = self._filter_baked_commits(
            repo_url,
            tag_shas,
            min_baking_delay_days,
            readonly,
            ref=f"refs/tags/{tag_prefix}",
        )

        if baked_sha:
            # Return the Tag object corresponding to the baked SHA
            # If multiple tags point to the same baked SHA, this returns the first one
            # (which is the highest semver tag because parsed_tags is sorted).
            for tag in parsed_tags:
                if tag.commit_sha == baked_sha:
                    return TagBakingResult(baked_tag=tag, latest_tag=latest_tag)

        return TagBakingResult(baked_tag=None, latest_tag=latest_tag)
