# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
from collections.abc import Sequence
from urllib.parse import urlparse

from recipe_engine import recipe_api


class BakingDelayApi(recipe_api.RecipeApi):
    """Encapsulates GCS-ledger-based baking delay checks.

    A "baking delay" is a mandatory stabilization window that commits must remain
    present in public branches before they are eligible to be rolled into
    downstream integration trees. This mitigates the risk of importing unstable
    revisions, regressions, or zero-day vulnerabilities from third-party sources.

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
    - Writing: Safe "fail closed" semantics are used; only official integration
      CI builders write new sentinels, while local dry-runs and try-jobs operate
      in read-only mode.
    """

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
            stderr = e.result.stderr or ""
            if self._is_concurrent_write_error(stderr):
                step_result = e.result
                step_result.presentation.status = self.m.step.WARNING
                step_result.presentation.step_text = (
                    "Some sentinels already existed (concurrent write skipped)"
                )
            else:
                raise
