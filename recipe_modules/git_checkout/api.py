# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import contextlib
import datetime
import json
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple, cast
from urllib.parse import urlparse

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2

if TYPE_CHECKING:  # pragma: no cover
    from . import DEPS


class Submodule(NamedTuple):
    name: str
    url: str
    path: str
    revision: str


class GitCheckoutApi(recipe_api.RecipeApi):
    """GitCheckoutApi provides support for cloning repositories using pure git."""

    m: DEPS

    _GIT_HASH_RE = re.compile("[0-9a-fA-F]{40}")

    def __call__(
        self,
        repo: str,
        path: recipe_api.Path | None = None,
        fallback_ref: str | None = None,
        revision: str | None = None,
        ignore_build_input: bool = False,
        step_name: str = "checkout",
        submodule_timeout: datetime.timedelta = datetime.timedelta(minutes=30),
        **kwargs: Any,
    ) -> tuple[recipe_api.Path, str]:
        """Clone a repository using git, respecting the Buildbucket input.

        Args:
            repo (str): The remote URL to check out.
            path (Path or None): The directory in which the repo will be checked out.
                If not specified, an appropriate directory will be selected and
                created automatically.
            fallback_ref (str or None): The ref to fetch and checkout if not specified
                by the Buildbucket input. Defaults to the main branch.
            revision (str or None): Always checkout the repository at this revision
                (commit hash, branch name, tag, etc.), ignoring the Buildbucket
                input.
            ignore_build_input (bool): Always checkout the repository at the
                "main" branch. This is equivalent to setting revision="main".
            step_name (str or None): Name of the top-level checkout step. If
                None or empty, no step nesting will be used.
            submodule_timeout (int or timedelta): Timeout for
                'git submodule update'.
        """
        if ignore_build_input:
            assert not revision, (
                "it's redundant to set both ignore_build_input and revision"
            )
            revision = "main"

        repo = self.m.sso.sso_to_https(repo)

        nest = self.m.step.nest(step_name) if step_name else contextlib.nullcontext()
        with nest as presentation, self.m.context(infra_steps=True):
            if presentation:
                # Present the remote URL prominently to help debugging.
                # Normalize SSO URLs to HTTPS to make them linkify.
                presentation.step_text = repo
            if revision:
                return self._checkout(
                    repo,
                    path=path,
                    ref=revision,
                    submodule_timeout=submodule_timeout,
                    **kwargs,
                )

            build_input = self.m.buildbucket.build.input
            if build_input.gerrit_changes:
                change = build_input.gerrit_changes[0]
                if (
                    f"https://{change.host.replace('-review', '')}/{change.project}"
                    == repo
                ):
                    return self._checkout_gerrit_change(
                        change,
                        path=path,
                        submodule_timeout=submodule_timeout,
                        **kwargs,
                    )
            elif build_input.gitiles_commit.project:
                gitiles_commit = build_input.gitiles_commit
                if f"https://{gitiles_commit.host}/{gitiles_commit.project}" == repo:
                    return self._checkout_gitiles_commit(
                        build_input.gitiles_commit,
                        path=path,
                        submodule_timeout=submodule_timeout,
                        **kwargs,
                    )
            return self._checkout(
                repo,
                path=path,
                ref=fallback_ref,
                submodule_timeout=submodule_timeout,
                **kwargs,
            )

    def _checkout_gitiles_commit(
        self,
        gitiles_commit: common_pb2.GitilesCommit,
        path: recipe_api.Path | None,
        **kwargs: Any,
    ) -> tuple[recipe_api.Path, str]:
        """Checkout a commit specified by a GitilesCommit."""
        url = f"https://{gitiles_commit.host}/{gitiles_commit.project}"
        return self._checkout(
            url, path=path, ref=gitiles_commit.id or gitiles_commit.ref, **kwargs
        )

    def _checkout_gerrit_change(
        self,
        gerrit_change: common_pb2.GerritChange,
        path: recipe_api.Path | None,
        **kwargs: Any,
    ) -> tuple[recipe_api.Path, str]:
        """Checkout a CL specified by a GerritChange, rebased onto its target branch."""
        change_details = self.m.gerrit.change_details(
            name="get change details",
            change_id=f"{gerrit_change.project}~{gerrit_change.change}",
            host=gerrit_change.host,
            test_data=cast(recipe_test_api.RecipeTestApi, self.m.json.test_api).output(
                {"branch": "main"}
            ),
        ).json.output
        base_ref = f"refs/heads/{change_details['branch']}"
        remote, change_ref = self.m.gerrit.resolve_change(gerrit_change)
        return self._checkout(
            remote,
            path=path,
            ref=change_ref,
            rebase_onto_ref=base_ref,
            **kwargs,
        )

    def _checkout(
        self,
        url: str,
        path: recipe_api.Path | None = None,
        ref: str | None = None,
        rebase_onto_ref: str | None = None,
        recursive: bool = False,
        submodules: bool = True,
        submodule_force: bool = False,
        submodule_paths: Sequence[str] | None = None,
        submodule_timeout: datetime.timedelta | None = None,
        remote: str = "origin",
        cache: bool = True,
        depth: int | None = None,
        filters: bool | str | Sequence[str] | None = None,
        use_packfiles: bool = True,
        tags: bool = True,
        insteadof: Mapping[str, str] | None = None,
        excluded_submodules: Sequence[str] | None = None,
        use_submodule_cache: bool = False,
        max_attempts: int = 1,
        max_fetch_jobs: int = 16,
        **kwargs: Any,
    ) -> tuple[recipe_api.Path, str]:
        """Clone a repo and return the checked out directory and revision.

        Args:
            url (str): URL of remote repo to use as upstream.
            path (Path): Directory to clone into.
            ref (str): Ref to fetch and checkout.
            rebase_onto_ref (str or None): If set, fetch this ref before
                fetching `ref` and rebase the checked-out commit onto it.
            recursive (bool): Whether to recursively fetch submodules.
            submodules (bool): Whether to sync and update submodules.
            submodule_force (bool): Whether to update submodules with --force.
            submodule_paths (list): List of path(s) to submodule(s).
            submodule_timeout (int or timedelta): Timeout for
                'git submodule update'.
            remote (str): Name of the remote to use.
            cache (bool): Whether to use the reference cache. Must be False when
                `depth` is set.
            depth (int or None): Depth in history of checkout. If None, do a
                full checkout. Cannot be combined with `cache=True`.
            filters (bool or str or seq[str]): Use git's --filter option. If
                True, uses "blob:none".
            use_packfiles (bool): Enable downloading precomputed packfiles from
                a CDN.
            insteadof ({str:str}) or None: map of url for setting up git insteadof
                rules. This also applies to submodules {old: new}.
            excluded_submodules [str] or None: list of submodules not to checkout.
            use_submodule_cache (bool): Whether to use experimental submodule caching.
            max_attempts (int): Maximum number of attempts to try 'git fetch'
                and 'git submodule update'.
        """
        if path is None:
            path = self.m.path.start_dir.joinpath(self.m.git.remote_alias(url))
        elif path == self.m.path.start_dir:
            raise ValueError("checkout must not be rooted at start_dir")
        if cache and depth is not None:
            raise ValueError(
                "cache cannot be used with shallow checkouts (depth is set)"
            )

        self.m.file.ensure_directory("makedirs", path)
        env = {}
        if insteadof:
            config = kwargs.setdefault("config", {})
            for key, value in insteadof.items():
                config[f"url.{value}.insteadOf"] = key

        with self.m.context(cwd=path, env=env):
            if self.m.path.exists(path / ".git"):  # pragma: no cover
                self.m.git.config_remove_section(f"remote.{remote}", **kwargs)
            else:
                self.m.git.init(**kwargs)
            self.m.git.remote_add(remote or "origin", url)
            # Enable the use of long paths to avoid path limit issues on Windows.
            self.m.git.config(
                "core.longpaths", "true", step_name="set core.longpaths", **kwargs
            )

            if use_packfiles:
                self._enable_packfiles(**kwargs)
            else:
                self._disable_packfiles(**kwargs)

            if cache:
                with self.m.step.nest("cache"), self.m.cache.guard("git"):
                    cache_path = self._create_update_git_cache(
                        url,
                        remote=remote,
                        use_packfiles=use_packfiles,
                        tags=tags,
                        depth=depth,
                        filters=filters,
                        **kwargs,
                    )
                    objects_path = cache_path / "objects"

                    # Configure the cache directory as an alternative objects
                    # directory for the checkout. Objects will be fetched from
                    # the local cache when possible, and added to the cache when
                    # fetched from the remote. See
                    # https://docs.gitlab.com/ee/development/git_object_deduplication.html#understanding-git-alternates
                    info = path / ".git" / "objects" / "info"
                    self.m.file.ensure_directory("makedirs object/info", info)
                    # On Windows, using file.write_text will result in CRLF line separator.
                    # CRLF cannot be correctly parsed by git when performing parse_alternates,
                    # the cache won't be used. Use file.write_raw to force LF line separator.
                    self.m.file.write_raw(
                        "alternates",
                        info / "alternates",
                        f"{objects_path}\n".encode(),
                    )

            def fetch(refspec: str, recurse_submodules: bool | None = None) -> None:
                self.m.utils.retry(
                    lambda: self.m.git.fetch(
                        repository=remote or "origin",
                        refspec=refspec,
                        tags=tags,
                        recurse_submodules=recurse_submodules,
                        depth=depth,
                        filters=filters,
                        max_jobs=max_fetch_jobs,
                        **kwargs,
                    ),
                    max_attempts=max_attempts,
                )

            base_revision: str | None = None
            if rebase_onto_ref:
                base_fetch_ref = rebase_onto_ref.removeprefix("refs/heads/")
                with self.m.step.nest(f"fetch {rebase_onto_ref}"):
                    fetch(base_fetch_ref)
                    # Capture FETCH_HEAD before the next fetch overwrites it.
                    base_revision = self.m.git.rev_parse(
                        "FETCH_HEAD",
                        step_test_data=lambda: self._stream_output_text("deadbeef"),
                    )

            if not ref:
                fetch_ref = "main"
                checkout_ref = "FETCH_HEAD"
            elif self._GIT_HASH_RE.match(ref):
                fetch_ref = ""
                checkout_ref = ref
            elif ref.startswith("refs/heads/"):
                fetch_ref = ref.removeprefix("refs/heads/")
                checkout_ref = "FETCH_HEAD"
            else:
                fetch_ref = ref
                checkout_ref = "FETCH_HEAD"
            # Download objects and refs to the checkout, implicitly using the
            # cache directory if enabled.
            fetch(fetch_ref, recurse_submodules=recursive or None)
            self.m.git.raw_checkout(ref=checkout_ref, force=True, **kwargs)
            step_test_data = kwargs.pop(
                "step_test_data",
                lambda: self._stream_output_text("deadbeef"),
            )
            sha = self.m.git.rev_parse("HEAD", step_test_data=step_test_data)
            self.m.git.clean(force=True, recursive=True, ignore_rules=True, **kwargs)
            if base_revision is not None:
                self.m.git.rebase(base_revision, rebase_merges=True)
            if submodules:
                with self.m.step.nest("submodule"):
                    if use_submodule_cache:
                        self._perform_cached_submodule_checkout_with_reference_flag(
                            path=path,
                            excluded_submodules=excluded_submodules,
                            insteadof=insteadof,
                            remote=remote,
                            use_packfiles=use_packfiles,
                            tags=tags,
                            depth=depth,
                            filters=filters,
                            max_attempts=max_attempts,
                            **kwargs,
                        )
                    else:
                        self._perform_regular_submodule_checkout(
                            excluded_submodules=excluded_submodules,
                            recursive=recursive,
                            submodule_force=submodule_force,
                            filters=filters,
                            submodule_timeout=submodule_timeout,
                            depth=depth,
                            submodule_paths=submodule_paths,
                            max_attempts=max_attempts,
                            **kwargs,
                        )
            return path, sha

    def _create_update_git_cache(
        self,
        url: str,
        remote: str = "",
        use_packfiles: bool = True,
        tags: bool = True,
        depth: int | None = None,
        filters: bool | str | Sequence[str] | None = None,
        **kwargs: Any,
    ) -> recipe_api.Path:
        remote = remote or "origin"

        o = urlparse(url)
        assert o.hostname is not None
        dirname = o.hostname + o.path.replace("-", "--").replace("/", "-")
        cache_path = self.m.path.cache_dir.joinpath("git", dirname)

        self.m.file.ensure_directory("makedirs", cache_path)

        with self.m.context(cwd=cache_path):
            objects_path = cache_path / "objects"
            if self.m.path.exists(objects_path):  # pragma: no cover
                self.m.git.config_remove_section(f"remote.{remote}", **kwargs)
            else:
                self.m.git.init(bare=True, **kwargs)
            # Configure the remote from which refs and objects will
            # be downloaded. If the cache is warm the remote may
            # already exist so we can't use `git remote add`.
            self.m.git.config(
                f"remote.{remote}.url",
                url,
                step_name="remote set-url",
                **kwargs,
            )

            # Enable the use of long paths to avoid path limit issues on Windows.
            self.m.git.config(
                "core.longpaths",
                "true",
                step_name="set core.longpaths",
                **kwargs,
            )

            if use_packfiles:
                self._enable_packfiles(**kwargs)
            else:
                self._disable_packfiles(**kwargs)

            # Make sure to fetch all refs into the cache, not just
            # the current HEAD.
            self.m.git.config_replace_all(
                f"remote.{remote}.fetch",
                "+refs/heads/*:refs/heads/*",
                value_regex=r"\+refs/heads/\*:.*",
                step_name="replace fetch configs",
                **kwargs,
            )

            # Git creates .git/shallow in shallow checkouts.
            is_shallow = self.m.path.exists(cache_path / "shallow")
            self.m.git.fetch(
                repository=remote,
                prune=True,
                tags=tags,
                depth=depth,
                # If the cache is shallow, and a non-shallow checkout is
                # requested (depth is None), we must unshallow the cache.
                unshallow=is_shallow and depth is None,
                filters=filters,
                force=True,
                **kwargs,
            )
            return cache_path

    def _perform_cached_submodule_checkout_with_reference_flag(
        self,
        path: recipe_api.Path,
        excluded_submodules: Sequence[str] | None,
        insteadof: Mapping[str, str] | None,
        remote: str,
        use_packfiles: bool,
        tags: bool,
        depth: int | None,
        filters: bool | str | Sequence[str] | None,
        max_attempts: int = 1,
        **kwargs: Any,
    ) -> None:
        submodules_entries = self._read_submodule_list(path)
        if not submodules_entries:
            return
        self.m.git(
            "submodule init",
            "submodule",
            "init",
        )
        for entry in submodules_entries:
            if excluded_submodules and entry.path in excluded_submodules:
                continue  # pragma: no cover
            module_url = self._rewrite_url_with_insteadof(entry.url, insteadof)
            with self.m.step.nest(f"create or update cache for {entry.path}"):
                cache_path = self._create_update_git_cache(
                    url=module_url,
                    remote=remote,
                    use_packfiles=use_packfiles,
                    tags=tags,
                    depth=depth,
                    filters=filters,
                    **kwargs,
                )
            self.m.utils.retry(
                lambda entry, cache_path: self.m.git(
                    f"submodule update {entry.name}",
                    "submodule",
                    "update",
                    "--reference",
                    cache_path,
                    entry.name,
                ),
                kwargs={"entry": entry, "cache_path": cache_path},
                max_attempts=max_attempts,
            )

    def _perform_regular_submodule_checkout(
        self,
        excluded_submodules: Sequence[str] | None,
        recursive: bool,
        submodule_force: bool,
        filters: bool | str | Sequence[str] | None,
        submodule_timeout: datetime.timedelta | None,
        depth: int | None,
        submodule_paths: Sequence[str] | None,
        max_attempts: int = 1,
        **kwargs: Any,
    ) -> None:
        with self.m.step.nest("submodule"):
            self.m.git.submodule_sync(**kwargs)
            if excluded_submodules:
                if not submodule_paths:
                    submodule_status = self.m.git(
                        "submodule status",
                        "submodule",
                        "status",
                        stdout=self.m.raw_io.output_text(),
                        step_test_data=lambda: self._stream_output_text(
                            "-0000000000000000000000000000000000000000 foo\n"
                            "-1111111111111111111111111111111111111111 bar\n"
                        ),
                    ).stdout.splitlines()
                    submodule_paths = [x.split()[1] for x in submodule_status]
                submodule_paths = [
                    sub for sub in submodule_paths if sub not in excluded_submodules
                ]
            self.m.utils.retry(
                lambda: self.m.git.submodule_update(
                    recursive=recursive,
                    force=submodule_force,
                    paths=submodule_paths,
                    filters=filters,
                    timeout=submodule_timeout,
                    depth=depth,
                    **kwargs,
                ),
                max_attempts=max_attempts,
            )

    def _rewrite_url_with_insteadof(
        self, url: str, insteadof: Mapping[str, str] | None
    ) -> str:
        if not insteadof:
            return url  # pragma: no cover
        for base, instead in reversed(list(insteadof.items())):
            if url.startswith(base):
                return url.replace(base, instead)
        return url

    def _read_submodule_revision(self, path: recipe_api.Path | str) -> str:
        ls_tree_output = (
            self.m.git(
                f"read revision for submodule {path}",
                "ls-tree",
                "HEAD",
                str(path),
                stdout=self.m.raw_io.output_text(),
                step_test_data=lambda: self._stream_output_text(
                    "160000 commit a35f4f773118ccfbd8d05102eb12a34097b1ee55  src/doc/nomicon\n",
                ),
            )
            .stdout.strip()
            .split()
        )
        if (
            len(ls_tree_output) != 4 or ls_tree_output[0] != "160000"
        ):  # pragma: no cover
            raise self.m.step.StepFailure(
                f"failed to retrieve revision for submodule {path}"
            )
        return ls_tree_output[2]

    def _read_submodule_list(self, path: recipe_api.Path) -> list[Submodule]:
        """Read .gitmodules file and look up the revision of each submodule. Return
        list of namedtuple in format (submodule_relative_path, repo_url, revision).

        Args:
            path (Path): Directory the git was cloned into.
        """
        submodules_info = []
        gitmodules_path = path / ".gitmodules"
        if not self.m.path.exists(gitmodules_path):
            return []
        with self.m.context(cwd=path):
            submodules_list = self.m.git.list_submodules()
        self.m.step.empty("All submodules").presentation.logs["list"] = json.dumps(
            submodules_list, indent=4
        )
        for submodule_name, submodule_entry in submodules_list.items():
            sub_path = submodule_entry.get("path")
            url = submodule_entry.get("url")
            if sub_path and url:
                # Only add submodule if path and url are present.
                revision = self._read_submodule_revision(submodule_name)
                submodules_info.append(
                    Submodule(
                        name=submodule_name,
                        url=url,
                        path=sub_path,
                        revision=revision,
                    )
                )
        return submodules_info

    def _enable_packfiles(self, **kwargs: Any) -> None:
        """Enable downloading precomputed packfiles from a CDN.

        This is more efficient than the default, which is for the Git server to
        serve packfiles directly.
        """
        self.m.git.config(
            "fetch.uriprotocols", "https", step_name="enable packfiles", **kwargs
        )

    def _disable_packfiles(self, **kwargs: Any) -> None:
        """Disable downloading precomputed packfiles from a CDN.

        This is needed when ACLs are granted through twosync, which isn't
        supported by the packfile CDN. (See also b/263109465.)
        """
        self.m.git.config(
            "fetch.uriprotocols", "", step_name="disable packfiles", **kwargs
        )

    def _stream_output_text(self, data: str) -> recipe_test_api.StepTestData:
        assert self.m.raw_io.test_api is not None
        return self.m.raw_io.test_api.stream_output_text(data)
