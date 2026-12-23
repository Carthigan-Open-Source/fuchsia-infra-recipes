# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import collections
import dataclasses
import datetime
import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, TypedDict
from urllib.parse import urlparse

from recipe_engine import config_types, recipe_api, recipe_test_api, step_data, util

from PB.recipe_modules.fuchsia.git.properties import InputProperties

if TYPE_CHECKING:
    from . import DEPS, TEST_API


class Author(TypedDict):
    name: str
    email: str


@dataclasses.dataclass
class CherryPair:
    has_equivalent: bool
    commit: str
    subject: str


class GitApi(recipe_api.RecipeApi):
    """GitApi provides support for Git."""

    m: DEPS
    test_api: TEST_API

    LOCAL_OPERATION_TIMEOUT = datetime.timedelta(minutes=5)
    REMOTE_OPERATION_TIMEOUT = datetime.timedelta(minutes=10)

    class RebaseError(recipe_api.StepFailure):
        pass

    _GIT_HASH_RE = re.compile("[0-9a-fA-F]{40}")

    def __init__(self, props: InputProperties, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._trace = props.trace
        self._initialized: bool = False

    def initialize(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        self._if_needed_disable_github()

    def _if_needed_disable_github(self) -> None:
        disable_github_experiments = {
            "fuchsia.disable_github",
            "pigweed.disable_github",
        }.intersection(self.m.buildbucket.build.input.experiments)

        if not disable_github_experiments:
            return

        experiment_name = disable_github_experiments.pop()
        with self.m.step.nest("block github access"):
            block_url = "https://blocked.example.com"
            urls_to_block = [
                "https://github.com",
                "ssh://git@github.com",
                "https://gitlab.com",
                "ssh://git@gitlab.com",
            ]
            for url in urls_to_block:
                self.m.step(
                    f"block {url} via experiment ({experiment_name})",
                    [
                        "git",
                        "config",
                        "--global",
                        "--add",
                        f"url.{block_url}.insteadof",
                        url,
                    ],
                )

    def __call__(
        self,
        step_name: str,
        *args: int | str | util.Placeholder | config_types.Path,
        config: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Return a git command step.

        Args:
            step_name: Name of the step.
            *args: Git command line arguments.
            config: Key-value mapping of git configs to set during this step.
        """
        trace = kwargs.pop("trace", self._trace)

        env = {
            # Disable noisy "advice" output that just clutters infra logs.
            "GIT_ADVICE": "0",
        }
        logs = []

        if trace:
            variables = [
                "GIT_TRACE",
                "GIT_TRACE2_EVENT",
                "GIT_DAPPER_TRACE",
                "GIT_TRACE_CURL",
                "GIT_TRACE_PACKET",
                "GIT_BACKENDINFO",
            ]

            env["GIT_CURL_VERBOSE"] = "1"

            trace_dir = self.m.path.mkdtemp()
            env["GIT_SSH_COMMAND"] = (
                "ssh -o SendEnv=GIT_DAPPER_TRACE -o SendEnv=GIT_BACKENDINFO"
            )
            for var in variables:
                log = trace_dir / f"{var}.log"
                env[var] = str(log)
                logs.append(log)

        config = config or {}
        # Disable automatic garbage collection. It makes come Git commands
        # occasionally take a very long time, and is unnecessary in
        # infrastructure where checkouts are generally short-lived.
        config.setdefault("gc.auto", "0")
        config.setdefault("gc.autoDetach", "0")
        config.setdefault("gc.autoPackLimit", "0")
        # When Git fetches new changes, the server sends them bundled in a
        # compressed "packfile". By default, if this packfile contains
        # fewer objects than fetch.unpackLimit (which defaults to 100),
        # Git tries to unpack it into individual loose object files.
        #
        # However, for small incremental fetches (such as Gerrit changes
        # in presubmit builds), the server sends a "thin" pack. Because
        # fetch negotiation advertises references from our shared
        # reference cache (configured via Git alternates) as 'haves',
        # the server assumes we possess these base objects and uses them
        # as delta bases to compress the transfer.
        #
        # Although `git unpack-objects` can read alternates, it is unable to
        # resolve thin pack deltas against base objects residing solely in an
        # alternates directory (they must be present locally in the repository's
        # own database to write loose files). This leaves any alternates-based
        # fetch prone to immediate failure with "unresolved deltas left after
        # unpacking".
        #
        # Setting fetch.unpackLimit to 1 forces Git to keep the changes
        # inside a packfile. This triggers `git index-pack --fix-thin`
        # instead, which robustly resolves delta references against
        # alternates and appends base objects directly to the local
        # packfile. This "thickens" the pack, allowing the fetch to succeed
        # and fully insulating the checkout from future shared cache pruning.
        config.setdefault("fetch.unpackLimit", "1")

        env["GIT_CONFIG_COUNT"] = str(len(config))
        for i, (k, v) in enumerate(sorted(config.items())):
            env[f"GIT_CONFIG_KEY_{i}"] = k
            env[f"GIT_CONFIG_VALUE_{i}"] = v

        cmd: list[int | str | util.Placeholder | config_types.Path] = ["git", *args]

        # Default timeout for generic git operations.
        kwargs.setdefault("timeout", datetime.timedelta(minutes=20))
        with self.m.context(env=env):
            if not trace:
                return self.m.step(step_name, cmd, **kwargs)

            with self.m.step.nest(step_name):
                try:
                    return self.m.step(step_name, cmd, **kwargs)
                finally:
                    self.m.path.mock_add_file(logs[0])
                    for log in logs:
                        if self.m.path.isfile(log):
                            self.m.file.read_text(self.m.path.basename(log), log)

    def apply_patchfile(
        self, patch: config_types.Path | str, **kwargs: Any
    ) -> step_data.StepData:
        """Apply the specified git patch file.

        Args:
            patch: Path to git patch file.
        """
        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        return self("apply patch", "apply", patch, **kwargs)

    def branch(
        self,
        contains: str | None = None,
        remotes: bool = False,
        step_name: str = "git branch",
    ) -> list[str]:
        """Run git branch.

        Args:
            contains (str): Return local branches which contain this ref.
            remotes (bool): Return only remote branches.
            step_name (str): Name of the step.
        """
        args = ["branch"]
        if remotes:
            args.append("--remotes")
        if contains:
            args += ["--contains", contains]
        timeout = (
            self.REMOTE_OPERATION_TIMEOUT if remotes else self.LOCAL_OPERATION_TIMEOUT
        )
        step = self(
            step_name,
            *args,
            timeout=timeout,
            trace=False,
            stdout=self.m.raw_io.output_text(),
        )
        step.presentation.logs["stdout"] = step.stdout
        lines = step.stdout.strip().splitlines()
        branches = []
        for line in lines:
            branch = line.strip()
            if remotes:
                branch = branch.removeprefix("origin/")
            branches.append(branch)
        return branches

    def init(
        self,
        bare: bool = False,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Create an empty git repository or re-initialize an existing one.

        Args:
            bare: Whether to create a bare repository.
        """
        args = ["init"]
        if bare:
            args.append("--bare")
        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        return self("git init", *args, **kwargs)

    def config(
        self,
        *args: str,
        step_name: str = "config",
        **kwargs: Any,
    ) -> step_data.StepData:
        """Set a config.

        Args:
            args (list of str): Command-line arguments to 'git config'.
        """
        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        return self(step_name, "config", *args, **kwargs)

    def config_remove_section(
        self,
        section: str,
        step_name: str = "remove section",
        **kwargs: Any,
    ) -> step_data.StepData:
        """Remove section from config.

        Args:
            section: Section to remove.
            step_name: Name of the step.
        """
        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        return self(step_name, "config", "--remove-section", section, **kwargs)

    def config_replace_all(
        self,
        name: str,
        value: str,
        value_regex: str | None = None,
        step_name: str = "git config replace all",
        **kwargs: Any,
    ) -> step_data.StepData:
        """Replace all matching config lines.

        Args:
            name: Name of config to replace.
            value: Value to replace config with.
            value_regex: Regex for multiline replacement.
            step_name: Name of the step.
        """
        args = ["config", "--replace-all", name, value]
        if value_regex:
            args.append(value_regex)
        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        return self(step_name, *args, **kwargs)

    def fetch(
        self,
        repository: str | None = None,
        refspec: str | None = None,
        all_remotes: bool = False,
        prune: bool = False,
        tags: bool = False,
        recurse_submodules: bool | Literal["on-demand"] | None = None,
        depth: int | None = None,
        filters: bool | str | Sequence[str] | None = False,
        step_name: str = "git fetch",
        unshallow: bool = False,
        force: bool = False,
        max_jobs: int = 16,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Fetch a ref.

        Args:
            repository: Repository to fetch. Must be set if `all_remotes` is
                not set.
            refspec: Refspec to fetch.
            all_remotes: Whether to fetch all remotes. Must be set if 'repository'
                is not set.
            prune: Whether to prune stale refs.
            tags: Whether to fetch tags.
            recurse_submodules: Whether to recurse submodules. Default in Git is
                "on-demand" unless git config is different. None means pass no
                options into git to use the default.
            depth: History fetch depth. If None, do a full fetch.
            filters: Use git's --filter option. If True, uses "blob:none".
            step_name: Passed through to __call__().
            unshallow: Whether to unshallow a shallow clone. If True, performs
                an unshallow fetch.
            force: If set to True, append "--force" flag to force the fetch.
        """
        assert (repository and not all_remotes) or (all_remotes and not repository), (
            "only one of `repository` or `all_remotes` can be set"
        )
        args = ["fetch"]
        if all_remotes:
            args.append("--all")
        if prune:
            args.append("--prune")
        if tags:
            args.append("--tags")
        args.extend(
            ("--jobs", str(min(max_jobs, max(2, self.m.platform.cpu_count // 2))))
        )
        if repository:
            args.append(repository)
        if refspec:
            args.append(refspec)
        if filters:
            if filters is True:
                args.append("--filter=blob:none")
            else:
                if isinstance(filters, str):
                    filters = (filters,)  # pragma: no cover
                args.extend(f"--filter={x}" for x in filters)

        # The default value for recurse-submodules is usually "on-demand"
        # (unless set otherwise in git config). If not specified by the caller
        # don't pass any --recurse-submodules argument.
        assert recurse_submodules in (True, False, None, "on-demand")
        if recurse_submodules is True:
            args.append("--recurse-submodules")
        elif recurse_submodules is False:
            args.append("--no-recurse-submodules")
        elif recurse_submodules == "on-demand":
            args.append("--recurse-submodules=on-demand")  # pragma: no cover

        if depth:
            args.extend(["--depth", str(depth)])
        if unshallow:
            assert not depth, "cannot fetch with both depth and unshallow"
            args.append("--unshallow")
        if force:
            args.append("--force")
        # Fetch can be slow, and we want to allow time for retries by git-retry.
        kwargs.setdefault("timeout", datetime.timedelta(minutes=20))
        return self(step_name, *args, **kwargs)

    def remote_add(
        self,
        remote: str,
        url: str,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Add a remote.

        Args:
            remote: Remote to add.
            url: URL of the remote.
        """
        return self("git remote", "remote", "add", remote, url, **kwargs)

    def rm(
        self,
        pathspec: str | config_types.Path,
        recursive: bool = False,
        step_name: str = "git rm",
        **kwargs: Any,
    ) -> step_data.StepData:
        """
        Remove files matching pathspec from the index.

        Args:
            pathspec: Pathspec to remove.
            recursive: Allow recursive removal.
            step_name: Name of the step.
        """
        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        args: list[str | config_types.Path] = ["rm"]
        if recursive:
            args.append("-r")
        args.append(pathspec)
        return self(step_name, *args, **kwargs)

    def rev_parse(
        self,
        ref: str,
        step_name: str = "git rev-parse",
        **kwargs: Any,
    ) -> str:
        """Parse a ref into a revision.

        Args:
            ref: Git ref to parse into revision.
            step_name: Name of the step.
        """
        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        return self(
            step_name, "rev-parse", ref, stdout=self.m.raw_io.output_text(), **kwargs
        ).stdout.strip()

    def rev_list_count(
        self,
        rev1: str,
        rev2: str | None = None,
        step_name: str = "git rev-list --count",
        test_data: str | None = None,
    ) -> int:
        """Return the number of revisions between rev1 and rev2.

        Args:
            rev1: The first git revision.
            rev2: The second git revision.
            step_name: Name of the step.
            test_data: Test output text.
        """
        if rev2 is None:
            rev_string = rev1
        else:
            rev_string = f"{rev1}..{rev2}"

        num_revisions = self(
            step_name,
            "rev-list",
            "--count",
            rev_string,
            timeout=self.LOCAL_OPERATION_TIMEOUT * 2,
            stdout=self.m.raw_io.output_text(),
            step_test_data=lambda: self._stream_output_text(test_data),
        ).stdout.strip()

        return int(num_revisions)

    def hash_object(
        self,
        hash_input: str,
        step_name: str = "git hash-object",
        step_test_data: Callable[[], recipe_test_api.StepTestData] | None = None,
    ) -> step_data.StepData:
        """Compute object ID.

        Args:
            hash_input: Hash input.
            step_name: Name of the step.
            step_test_data: Callback returning test data.
        """
        if not step_test_data:
            mock_hash = hashlib.sha1(hash_input.encode()).hexdigest()
            step_test_data = lambda: self._stream_output_text(mock_hash)
        return self(
            step_name,
            "hash-object",
            self.m.raw_io.input(hash_input),
            timeout=self.LOCAL_OPERATION_TIMEOUT,
            stdout=self.m.raw_io.output_text(),
            step_test_data=step_test_data,
        )

    def remote_alias(self, remote: str) -> str:
        """Convert a git remote URL to a short distinctive string.

        The result is based on the prefix of the remote's hostname as well as
        the path.

        E.g. "https://fuchsia.googlesource.com/foo/bar.git" becomes
        "fuchsia-foo-bar".
        """
        url = urlparse(remote)
        path = url.path.removesuffix(".git").strip("/")
        host = url.netloc.split(".")[0]
        return host + "-" + path.replace("/", "-")

    def clean(
        self,
        step_name: str = "git clean",
        force: bool | Literal[2] = False,
        recursive: bool = False,
        ignore_rules: bool = False,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Remove untracked files from working tree.

        Args:
            step_name: Name to use for the step.
            force: Clean with force. If 2, use "-ff".
            recursive: Recurse into directories.
            ignore_rules: -x option: use ignore rules from -e.
        """
        args = ["clean"]

        if force:
            args.append("-f")
            if force > True:
                args.append("-f")

        if recursive:
            args.append("-d")
        if ignore_rules:
            args.append("-x")
        return self(step_name, *args, **kwargs)

    def raw_checkout(
        self,
        step_name: str = "git checkout",
        ref: str | None = None,
        force: bool = False,
        branch: str | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Run a git checkout.

        Args:
            step_name: Name of the step.
            ref: Ref to checkout.
            force: Checkout with force.
            branch: Checkout new branch with this name.
        """
        args = []
        args.append("checkout")
        if force:
            args.append("-f")
        if branch:
            args += ["-b", branch]
        if ref:
            args.append(ref)
        return self(step_name, *args, **kwargs)

    def submodule_sync(
        self,
        step_name: str = "git submodule sync",
        recursive: bool = False,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Run `git submodule sync`.

        This synchronizes submodules' remote URL configuration setting to the
        values specified in the superproject's .gitmodules file.

        Args:
            step_name: Name of the step.
            recursive: Recursively sync submodules.
        """
        args = ["submodule", "sync"]
        if recursive:
            args.append("--recursive")
        return self(step_name, *args, **kwargs)

    def submodule_update(
        self,
        step_name: str = "git submodule update",
        recursive: bool = False,
        force: bool = False,
        init: bool = True,
        paths: Sequence[str] | None = None,
        remote: bool = False,
        filters: bool | str | Sequence[str] | None = False,
        fetch: bool = True,
        checkout: bool = False,
        depth: int | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Run `git submodule update`.

        This checks out the submodules specified by `paths` (or, by default, all
        submodules) at the revisions currently specified by the superproject.

        Args:
            step_name: Name of the step.
            recursive: Recursively update submodule.
            force: Force-update submodule.
            init: Initialize uninitialized submodules.
            paths: Path(s) to submodule(s).
            remote: Update to remote tracking branch.
            filters: Use git's --filter option. If True, uses "blob:none".
            fetch: Whether to fetch when doing the submodule update.
            checkout: Force submodules to be checked out even if they have 'update = none'
                in .gitmodules.
        """
        args = ["submodule", "update"]
        if init:
            args.append("--init")
        if recursive:
            args.append("--recursive")
        if force:
            args.append("--force")
        if remote:
            args.append("--remote")
        if checkout:
            args.append("--checkout")
        if not fetch:
            args.append("--no-fetch")
        if depth:
            args.extend(["--depth", str(depth)])
        args.extend(("--jobs", str(min(16, max(2, self.m.platform.cpu_count // 2)))))
        if filters:
            if filters is True:
                args.append("--filter=blob:none")
            else:
                if isinstance(filters, str):
                    filters = (filters,)  # pragma: no cover
                args.extend(f"--filter={x}" for x in filters)

        if paths:
            args.extend(paths)
        return self(step_name, *args, **kwargs)

    def commit(
        self,
        message: str | None = None,
        no_edit: bool = False,
        step_name: str = "git commit",
        files: Sequence[str | config_types.Path] = (),
        amend: bool = False,
        allow_empty: bool = False,
        all_tracked: bool = False,
        all_files: bool = False,
        no_verify: bool = False,
        author_override: Author | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Run git commit in the current working directory.

        Args:
            message: The message to attach to the commit. Mutually exclusive with
                'no_edit'.
            no_edit: Do not edit commit message. Mutually exclusive with 'message'.
            step_name: Name of the step.
            files: The set of files containing changes to commit.
            amend: Whether to amend the previous commit.
            allow_empty: Whether to allow an empty commit.
            all_tracked: Stage all tracked files before committing. If True,
                files must be empty and all_files must be False.
            all_files: Stage all files (even untracked) before committing. If
                True, files must be empty and all_tracked must be False.
            no_verify: Skip running commit hooks.
            author_override: Dict representation of a git.Commit_User
                containing name and email keys. If specified, override the author of
                the commit.
        """
        assert (message and not no_edit) or (not message and no_edit)
        cmd: list[str | config_types.Path] = ["commit"]
        if message:
            cmd += ["-m", message]
        if no_edit:
            cmd.append("--no-edit")
        if amend:
            cmd.append("--amend")
        if allow_empty:
            cmd.append("--allow-empty")
        if all_tracked:
            assert not all_files
            assert not files
            cmd.append("-a")
        elif all_files:
            assert not files
            self.add(add_all=True)
        else:
            cmd.extend(files)
        if no_verify:
            cmd.append("--no-verify")
        if author_override:
            cmd += [
                "--author",
                f"{author_override['name']} <{author_override['email']}>",
            ]
        return self(step_name, *cmd, **kwargs)

    def tag(self, name: str, step_name: str = "git tag") -> step_data.StepData:
        """Create a tag.

        Args:
            name: Name of tag.
            step_name: Name of the step.
        """
        return self(step_name, "tag", name, timeout=self.LOCAL_OPERATION_TIMEOUT)

    def add(
        self,
        step_name: str = "git add",
        pathspec: str | config_types.Path | None = None,
        add_all: bool = False,
        intent_to_add: bool = False,
        only_tracked: bool = False,
        force: bool = False,
        update: bool = False,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Add file contents to index.

        Args:
            step_name: Name of the step.
            pathspec: Add pathspec to index.
            add_all: Make index match the working tree.
            intent_to_add: Move any new files into tracked state.
            only_tracked: Add all tracked files to the index, and no untracked files
                implies add_all=False.
            force: Allow adding otherwise ignored files.
            update: Add changes to all known files, ignore untracked files.
        """
        args: list[str | config_types.Path] = ["add"]
        if only_tracked:
            assert not add_all, "only_tracked and add_all cannot be set together"
            args.append("--update")
        if add_all:
            args.append("--all")
        if intent_to_add:
            args.append("--intent-to-add")
        if force:
            args.append("--force")
        if update:
            args.append("--update")
        if pathspec:
            args.append("--")
            args.append(pathspec)
        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        return self(step_name, *args, **kwargs)

    def submodule_status(
        self,
        step_name: str = "git submodule status",
        recursive: bool = False,
    ) -> list[str]:
        args = ["submodule", "status"]
        if recursive:
            args.append("--recursive")
        step = self(
            step_name,
            *args,
            trace=False,
            stdout=self.m.raw_io.output_text(),
        )
        step.presentation.logs["stdout"] = step.stdout
        lines = step.stdout.strip().split("\n")
        return lines

    def status(
        self, step_name: str = "git status", **kwargs: Any
    ) -> step_data.StepData:
        """Displays the state of the working directory and staging area.

        Args:
            step_name: Name of the step.
        """
        args = ["status"]
        return self(step_name, *args, **kwargs)

    def ls_files(
        self,
        step_name: str = "git ls-files",
        modified: bool = False,
        deleted: bool = False,
        others: bool = False,
        exclude_standard: bool = False,
        line_termination: bool = False,
        file: str | None = None,
        test_data: str = "hello",
        **kwargs: Any,
    ) -> step_data.StepData:
        """List files in index.

        Args:
            step_name: Name of the step.
            modified: Include modified files.
            deleted: Include deleted files.
            others: Include untracked files.
            exclude_standard: Add standard Git exclusions.
            line_termination: -z option: null byte termination on output.
            file: Filepath or regex to filter for.
            test_data: Test data stdout.
        """
        args = ["ls-files"]
        if modified:
            args.append("--modified")
        if deleted:
            args.append("--deleted")
        if exclude_standard:
            args.append("--exclude-standard")
        if others:
            args.append("--others")
        if line_termination:
            args.append("-z")
        if file:
            args += ["--", file]
        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        return self(
            step_name,
            *args,
            stdout=self.m.raw_io.output_text(),
            step_test_data=lambda: self._stream_output_text(test_data),
            **kwargs,
        )

    def diff(
        self,
        *files: config_types.Path,
        step_name: str = "git diff",
        ref_base: str = "HEAD",
        ref: str | None = None,
        patch_file: config_types.Path | None = None,
        unified: int | None = None,
        cached: bool = False,
        exit_code: bool = False,
        name_only: bool = False,
        step_test_data: Callable[[], recipe_test_api.StepTestData] | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Run git diff in the current working directory.

        Args:
            files: Files to be diffed.
            step_name: Name of the step.
            ref_base: Base ref for diff.
            ref: Secondary ref for diff.
            patch_file: Path to patch file.
            unified: Generate diff with `unified` lines of context.
            cached: Get staged files.
            exit_code: Exit with codes similar to diff(1).
            name_only: Show only the name of each changed file.
            step_test_data: Callback returning test data.
        """
        if step_test_data is None:
            step_test_data = lambda: self._stream_output_text(
                """
            diff --git a/recipe_modules/fuchsia/api.py b/recipe_modules/fuchsia/api.py
            index 429e4612..83925ff3 100644
            --- a/recipe_modules/fuchsia/api.py
            +++ b/recipe_modules/fuchsia/api.py
            @@ -562,15 +562,6 @@ class FuchsiaApi(recipe_api.RecipeApi):
            -    # arm64 hardware targets have a stable version of Zedboot on their
            -    # recovery partition, we do not want to send the build Zedboot to
            -    # overwrite it.
            -    if build.target == 'arm64' and device_type != 'QEMU':
            -      for image in build.images.keys():
            -        # Matches both 'zircon-r' and 'zircon-r.signed'
            -        if 'zircon-r' in image:
            -          del build.images[image]
            """
            )
        args = ["diff"]
        if ref_base:
            args.append(ref_base)
        if ref:
            args.append(ref)
        if unified is not None:
            args.append(f"--unified={int(unified)}")
        if cached:
            args.append("--cached")
        if exit_code:
            args.append("--exit-code")
        if name_only:
            args.append("--name-only")
        # Raise the timeout if it takes more time, commits that "rewrite the
        # world" could take more time.
        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        return self(
            step_name,
            *args,
            *files,
            step_test_data=step_test_data,
            stdout=self.m.raw_io.output_text(leak_to=patch_file),
            **kwargs,
        )

    def log(
        self,
        step_name: str = "git log",
        depth: int = 10,
        fmt: str | None = None,
        test_data: str = "aabbccdd",
        **kwargs: Any,
    ) -> step_data.StepData:
        """Get git log.

        Args:
            step_name: Name of the step.
            depth: Commit depth of log.
            fmt: Format string to pass to '--pretty'.
            test_data: Raw test data.
        """
        args = ["log", "-n", str(depth)]
        if fmt:
            args += [f"--pretty={fmt}"]
        # Raise the timeout if it takes more time, very long log requests could
        # take a while.
        return self(
            step_name,
            *args,
            timeout=self.LOCAL_OPERATION_TIMEOUT,
            stdout=self.m.raw_io.output_text(add_output_log=True),
            step_test_data=lambda: self._stream_output_text(test_data),
            **kwargs,
        )

    def escape_string(self, x: str) -> str:
        """Escape a string for use with the message= or hashtag= push options.

        For more see
        https://gerrit-review.googlesource.com/Documentation/user-upload.html#patch_set_description
        """
        for ch in "%^@.,~-+_:/!'\"[](){}":
            x = x.replace(ch, f"%{ord(ch):02x}")
        return x.replace(" ", "_")

    Notify = (
        Literal["NONE"] | Literal["OWNER"] | Literal["OWNER_REVIEWERS"] | Literal["ALL"]
    )

    def upload_cl(
        self,
        upstream_ref: str = "main",
        labels: Mapping[str, int] | None = None,
        cl_notify_option: Notify | None = None,
        cc_emails: Sequence[str] | None = None,
        reviewer_emails: Sequence[str] | None = None,
        hashtags: Sequence[str] | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Upload a CL to Gerrit via `git push`.

        Args:
            upstream_ref: Upstream ref to upload CL to.
            labels: Mapping of Gerrit labels and scores to apply.
            cl_notify_option: Whom to send CL notifications to.
            cc_emails: Emails to CC on the CL.
            reviewer_emails: Emails to set as reviewers on the CL.
            hashtags: Add hashtags to the uploaded CL.
            kwargs: Passed through to `self.push()`.
        """
        labels = labels or {}
        # Apply labels at push time rather than using `api.gerrit.set_review()`
        # to apply them post-push in order to avoid extra Gerrit API requests as
        # well as a possible race condition when applying labels to a very
        # recently pushed change. See
        # https://gerrit-review.googlesource.com/Documentation/user-upload.html#review_labels.
        gerrit_options = []
        for label, score in sorted(labels.items()):
            if score != 0:
                # Label push options look like "l=Commit-Queue+2".
                gerrit_options.append("l=%s%+d" % (label, score))
        if cl_notify_option:
            gerrit_options.append(f"notify={cl_notify_option}")
        if cc_emails:
            gerrit_options.extend(f"cc={c}" for c in cc_emails)
        if reviewer_emails:
            gerrit_options.extend(f"r={r}" for r in reviewer_emails)
        if hashtags:
            gerrit_options.extend(f"hashtag={self.escape_string(h)}" for h in hashtags)
        push_ref = f"HEAD:refs/for/{upstream_ref}"
        if gerrit_options:
            push_ref += "%" + ",".join(gerrit_options)
        return self.push(push_ref, **kwargs)

    def push(
        self,
        refs: str | Sequence[str],
        step_name: str = "git push",
        remote: str = "origin",
        atomic: bool = False,
        options: Sequence[str] = (),
        dryrun: bool = False,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Run a git push for a ref or sequence of refs.

        Args:
            refs: Ref or sequence of refs to push to remote.
            step_name: Name of the step.
            remote: Remote repository to push to.
            atomic: Request atomic transaction on remote side.
                NOTE: This option is ignored by Gerrit.
            options: Server-specific options passed to the --push-option flag.
            dryrun: Push in dryrun mode.
        """
        args = ["push"]
        if atomic:
            args.append("--atomic")
        if dryrun:
            args.append("--dry-run")
        for option in options:
            args.extend(["--push-option", option])
        args.append(remote)
        if isinstance(refs, str):
            args.append(refs)
        else:
            args.extend(refs)
        return self(step_name, *args, **kwargs)

    def cherry_pick(
        self,
        commit: str,
        strategy_option: str | None = None,
        step_name: str = "git cherry-pick",
    ) -> step_data.StepData:
        """Cherry-pick a commit.

        Args:
            commit: Commit to cherry-pick as sha1.
            strategy_option: Use merge strategy option.
            step_name: Name of the step.
        """
        args = ["cherry-pick", commit]
        if strategy_option:
            args += ["--strategy-option", strategy_option]
        # Raise the timeout if it takes more time.
        return self(step_name, *args, timeout=self.LOCAL_OPERATION_TIMEOUT)

    CherryPair = CherryPair

    def cherry(
        self,
        *,
        destination: str | None = None,
        source: str | None = None,
        limit: str | None = None,
        verbose: bool = False,
        step_name: str = "git cherry",
        test_data: Sequence[CherryPair] | None = None,
    ) -> list[CherryPair]:
        """Lists commits in upstream not yet in downstream

        Args:
            destination: Branch receiving changes, defaults to HEAD.
            source: Branch with additional changes, defaults to HEAD's upstream.
            limit: Do not report commits up to (and including) limit.
            verbose: If true, pass -v to git cherry.
            step_name: Name of the step.
        """
        args = ["cherry"]
        if verbose:
            args.append("-v")
        if limit:
            assert source, "if limit is provided source must be too"
        if source:
            assert destination, "if source is provided destination must be too"
        if destination:
            args.append(destination)
        if source:
            args.append(source)
        if limit:
            args.append(limit)

        test_data = test_data or [
            CherryPair(True, "a" * 40, "subject a"),
            CherryPair(False, "b" * 40, "subject b"),
        ]

        raw_test_data = []
        for x in test_data:
            line = f"{'-' if x.has_equivalent else '+'} {x.commit}"
            if verbose:
                line += f" {x.subject if x.subject else 'mock commit subject'}"
            raw_test_data.append(line)

        step = self(
            step_name,
            *args,
            stdout=self.m.raw_io.output_text(add_output_log=True),
            step_test_data=lambda: self._stream_output_text(
                "\n".join(raw_test_data),
            ),
            timeout=self.LOCAL_OPERATION_TIMEOUT,
        )

        result: list[CherryPair] = []
        for line in step.stdout.strip().splitlines():
            parts = line.split(maxsplit=2)
            has_equivalent = parts[0]
            commit = parts[1]
            assert has_equivalent in ("-", "+"), has_equivalent
            assert len(commit) == 40, commit
            result.append(
                CherryPair(
                    has_equivalent=has_equivalent == "-",
                    commit=commit,
                    subject=parts[2] if len(parts) > 2 else "",
                ),
            )

        return result

    def revert(
        self,
        commit: str,
        strategy_option: str | None = None,
        step_name: str = "git revert",
    ) -> step_data.StepData:
        """Revert a commit.

        Args:
            commit: Commit to revert as sha1.
            strategy_option: Use merge strategy option.
            step_name: Name of the step.
        """
        args = ["revert", commit]
        if strategy_option:
            args += ["--strategy-option", strategy_option]
        # Raise the timeout if it takes more time.
        return self(step_name, *args, timeout=self.LOCAL_OPERATION_TIMEOUT)

    def rebase(
        self,
        ref: str,
        rebase_merges: bool = False,
        **kwargs: Any,
    ) -> None:
        """Run rebase with the given arguments.

        If a StepFailure occurs, abort the rebase and re-raise the
        error.
        """
        args = ["rebase"]
        if rebase_merges:
            args.append("--rebase-merges")
        args.append(ref)
        # Rebases may take a long time for large merge commits, so use a
        # relatively high timeout.
        kwargs.setdefault("timeout", datetime.timedelta(minutes=10))
        try:
            self("git rebase", *args, **kwargs)
        except self.m.step.StepFailure:  # pragma: no cover
            self("git rebase abort", "rebase", "--abort", ok_ret="any")
            raise self.RebaseError("Failed to rebase")

    def get_hash(self, commit: str = "HEAD", **kwargs: Any) -> str:
        """Find and return the hash of the given commit."""
        step_test_data = kwargs.pop(
            "step_test_data",
            lambda: self._stream_output_text("deadbeef"),
        )
        return self.rev_parse(commit, step_test_data=step_test_data)

    def describe(
        self,
        step_name: str = "git describe",
        commit: str = "HEAD",
        tags: bool = True,
        contains: bool = False,
        exact_match: bool = True,
        expected_num: int | None = None,
        test_data: Callable[[], recipe_test_api.StepTestData] | None = None,
        **kwargs: Any,
    ) -> list[str]:
        """Describe a commit by its tag(s).

        Args:
            step_name: Name of the step.
            commit: Ref to describe.
            tags: If True, use any tag in refs/tags namespace. Otherwise,
                only use annotated tags.
            contains: If True, find the tag that comes after the given commit.
                Automatically implies 'tags' flag.
            exact_match: If True, only output exact tag matches to the given
                commit.
            expected_num: If specified, raise exception if expected number
                of tags which describe the given commit is not equal to actual.
            test_data: If specified, overwrite step test data.

        Returns:
            tag(s) describing the commit.
        """
        if test_data is None:
            test_data = lambda: self._stream_output_text("testtag1\ntesttag2")
        cmd = ["describe"]
        if tags is True:
            cmd.append("--tags")
        if contains is True:
            cmd.append("--contains")
        if exact_match is True:
            cmd.append("--exact-match")
        cmd.append(commit)
        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        step = self(
            step_name,
            *cmd,
            stdout=self.m.raw_io.output_text(add_output_log=True),
            step_test_data=test_data,
            ok_ret="any",
            **kwargs,
        )
        # An error will be raised if the commit has no tags to describe it.
        matching_tags = [] if step.retcode else step.stdout.strip().split("\n")
        if expected_num is not None and len(matching_tags) != expected_num:
            raise self.m.step.StepFailure(
                f"Expected number of matching tags ({expected_num}) does not match actual ({len(matching_tags)})."
            )
        return matching_tags

    def get_remote_url(
        self,
        name: str,
        step_test_data: Callable[[], recipe_test_api.StepTestData] | None = None,
        **kwargs: Any,
    ) -> str:
        """Find and return the URL of given remote."""
        if not step_test_data:
            step_test_data = lambda: self._stream_output_text(
                "https://fuchsia.googlesource.com/fuchsia"
            )
        return self.config(
            f"remote.{name}.url",
            stdout=self.m.raw_io.output_text(),
            step_test_data=step_test_data,
            **kwargs,
        ).stdout.strip()

    def get_timestamp(
        self,
        commit: str = "HEAD",
        step_name: str = "get commit ts",
        **kwargs: Any,
    ) -> str:
        """Find and return the timestamp of the given commit.

        Args:
            commit: Ref to get timestamp for.
            step_name: Name of the step.
        """
        step_test_data = kwargs.pop(
            "step_test_data",
            lambda: self._stream_output_text("1473312770"),
        )
        args = ["show", commit, "--format=%at", "--no-patch"]
        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        return self(
            step_name,
            *args,
            step_test_data=step_test_data,
            stdout=self.m.raw_io.output_text(),
            **kwargs,
        ).stdout.strip()

    def get_baked_commit(
        self,
        ref: str = "HEAD",
        min_baking_delay_days: int = 0,
        step_name: str = "get baked commit",
        **kwargs: Any,
    ) -> str | None:
        """Find and return the newest commit on ref that is older than min_baking_delay_days.

        Args:
            ref: The branch or revision to search.
            min_baking_delay_days: Minimum age in days required for the commit.
            step_name: Name of the step.
        """
        if min_baking_delay_days <= 0:
            # Resolve symbolic refs (e.g. "HEAD", "main") to a 40-character commit
            # hash for consistency with CIPD tagging and positive baking delays.
            step_test_data = kwargs.pop(
                "step_test_data",
                lambda: self._stream_output_text("a" * 40),
            )
            return self.rev_parse(
                ref,
                step_name=step_name,
                step_test_data=step_test_data,
                **kwargs,
            )

        with self.m.step.nest(step_name):
            is_shallow = self(
                "check shallow repository",
                "rev-parse",
                "--is-shallow-repository",
                stdout=self.m.raw_io.output_text(),
                step_test_data=lambda: self._stream_output_text("false"),
            ).stdout.strip()
            if is_shallow == "true":
                raise self.m.step.StepFailure(
                    f"Cannot calculate baked commit on a shallow repository for {ref!r}. "
                    "Shallow clones are disallowed for baked uploader checkouts."
                )

            now_dt = self.m.time.utcnow().replace(tzinfo=datetime.UTC)
            threshold_dt = now_dt - datetime.timedelta(days=min_baking_delay_days)
            threshold_ts = int(threshold_dt.timestamp())
            step_test_data = kwargs.pop(
                "step_test_data",
                lambda: self._stream_output_text("a" * 40),
            )
            # Query the commit history for the newest commit on ref older than
            # threshold_ts. Return codes 0 and 128 are allowed so that missing refs
            # can be handled gracefully.
            kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
            kwargs.setdefault("ok_ret", (0, 128))
            res = self(
                "git log",
                "log",
                "-1",
                f"--before={threshold_ts}",
                "--format=%H",
                ref,
                step_test_data=step_test_data,
                stdout=self.m.raw_io.output_text(),
                **kwargs,
            )
            commit = res.stdout.strip() if res.retcode == 0 else ""
            if not commit:
                res.presentation.step_text = (
                    f"No commit found older than {min_baking_delay_days}d"
                )
                return None
            res.presentation.step_text = (
                f"Newest baked commit: {commit[:8]} (>= {min_baking_delay_days}d old)"
            )
            return commit

    def get_author_name(
        self,
        step_name: str = "get commit author name",
        commit: str = "HEAD",
        **kwargs: Any,
    ) -> str:
        """Find and return the author name of the given commit.

        Args:
            step_name: Name of the step.
            commit: Ref to get author name for.
        """
        step_test_data = kwargs.pop(
            "step_test_data",
            lambda: self._stream_output_text("global-integration-roller"),
        )
        args = [
            "show",
            commit,
            "-s",
            "--format=%an",
        ]

        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        return self(
            step_name,
            *args,
            step_test_data=step_test_data,
            stdout=self.m.raw_io.output_text(),
            **kwargs,
        ).stdout.strip()

    def get_author_email(
        self,
        step_name: str = "get commit author email",
        commit: str = "HEAD",
        **kwargs: Any,
    ) -> str:
        """Find and return the author email of the given commit.

        Args:
            step_name: Name of the step.
            commit: Ref to get author email for.
        """
        step_test_data = kwargs.pop(
            "step_test_data",
            lambda: self._stream_output_text(
                "global-integration-roller@fuchsia.infra.roller.fuchsia-infra.iam.gserviceaccount.com"
            ),
        )
        args = [
            "show",
            commit,
            "-s",
            "--format=%ae",
        ]

        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        return self(
            step_name,
            *args,
            step_test_data=step_test_data,
            stdout=self.m.raw_io.output_text(),
            **kwargs,
        ).stdout.strip()

    def get_commit_message(
        self,
        step_name: str = "get commit msg",
        commit: str = "HEAD",
        oneline: bool = False,
        **kwargs: Any,
    ) -> str:
        """Get message of the given commit.

        Args:
            step_name: Name of the step.
            commit: Git ref to get message for.
            oneline: Whether to shorten message to one line.
        """
        step_test_data = kwargs.pop(
            "step_test_data",
            lambda: self._stream_output_text("[foo] bar\nbaz\n"),
        )
        args = [
            "show",
            commit,
            "--format=%B",
            "--no-patch",
        ]
        if oneline is True:
            args.append("--oneline")
        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        step = self(
            step_name,
            *args,
            step_test_data=step_test_data,
            stdout=self.m.raw_io.output_text(),
            trace=False,
            **kwargs,
        )
        commit_msg = step.stdout.strip()
        step.presentation.logs["commit message"] = commit_msg.splitlines()
        return commit_msg

    def get_changed_files(
        self,
        step_name: str = "git diff-tree",
        base: str | None = None,
        commit: str = "HEAD",
        ignore_submodules: bool = True,
        test_data: Sequence[str] = ("foo/bar/baz", "foo/baz"),
        **kwargs: Any,
    ) -> list[str]:
        """Return a list of files changed/added/removed in a CL.

        Args:
            step_name: Name of the step.
            base: Git ref to diff against.
            commit: Git ref to get the files for.
            ignore_submodules: Whether to ignore changes to submodules.
            test_data: Mock list of changed files.
            **kwargs: Passed through to __call__().
        """
        args = [
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            # Consider a file as a rename if it is an exact copy.
            "--find-renames=100%",
            # Filter (exact) renames as they are unchanged.
            # Filter deleted files as they are not in the repo anymore
            # and we cannot run static analysis on them. If they were relevant
            # to affected test computation the build would have failed before
            # we got here.
            "--diff-filter=rd",
            "-r",  # Recurse into subrepos.
            # Separate results with nuls - otherwise git will do really ugly
            # escaping of non-ASCII characters in file names.
            "-z",
        ]
        if ignore_submodules:
            # We do not expand submodules yet. There is no useful analysis to be
            # done on the existence of a roll unless we can see what changed in
            # it.
            args.append("--ignore-submodules=all")
        if base:
            args.append("--merge-base")
            args.append(base)
        args.append(commit)

        kwargs.setdefault("timeout", self.LOCAL_OPERATION_TIMEOUT)
        step = self(
            step_name,
            *args,
            step_test_data=lambda: self._stream_output_text(
                "".join(f"{f}\x00" for f in test_data)
            ),
            stdout=self.m.raw_io.output_text(),
            trace=False,
            **kwargs,
        )
        stdout = step.stdout.strip("\0")
        files = stdout.split("\0") if stdout else []
        step.presentation.logs["files"] = self.m.json.dumps(files, indent=2)
        return files

    def snap_branch(
        self,
        snap_ref: str,
        branch: str,
        message: str,
        path: config_types.Path | None = None,
        push: bool = False,
        tmp_branch: str = "tmp_branch",
        step_name: str = "snap branch",
    ) -> None:
        """Snap a target branch to specified ref, i.e. overwrite target branch
        to be equal to specified ref without losing previous history.

        Args:
            snap_ref: commit hash ref to snap to.
            branch: target branch to apply snap.
            message: snap commit message.
            path: directory to checkout in.
            push: push snap to target branch.
            tmp_branch: temporary branch name.
            step_name: Name of the step.
        """
        path = path or self.m.path.mkdtemp("snap_branch")
        with self.m.step.nest(step_name), self.m.context(cwd=path):
            self.fetch(repository="origin", refspec=branch)
            self.raw_checkout(ref=branch)
            # If branch HEAD is already at snap ref, no further action needed.
            if self.get_hash() == snap_ref:
                return

            remote_branch = f"origin/{branch}"
            # Create temporary branch off target branch.
            self.raw_checkout(ref=remote_branch, branch=tmp_branch)
            # Reset temporary branch to snap ref, preserving history.
            self.reset(snap_ref, hard=True)
            self.merge(remote_branch, strategy="ours", message=message)
            if push:
                # Push snapped temporary branch to target branch.
                self.push(f"{tmp_branch}:refs/heads/{branch}")

    def merge(
        self,
        ref: str,
        step_name: str = "git merge",
        strategy: str | None = None,
        message: str | None = None,
        commit: bool = True,
    ) -> step_data.StepData:
        """Merge ref into current branch.

        Args:
            ref: Ref to merge locally.
            step_name: Name of the step.
            strategy: Merge strategy. See git-merge docs.
            message: Commit message for merge commit in case one is created.
            commit: Whether to commit the merge or leave it in the staging area.
        """
        args = ["merge"]
        if strategy:
            args += ["--strategy", strategy]
        args.append(ref)
        if message:
            args += ["--message", message]
        if not commit:
            args.append("--no-commit")
        return self(step_name, *args, timeout=self.REMOTE_OPERATION_TIMEOUT)

    def is_ancestor(
        self,
        step_name: str = "is ancestor",
        commit_1: str = "HEAD",
        commit_2: str = "HEAD",
    ) -> bool:
        """Check if commit_1 is an ancestor of commit_2.

        Args:
            step_name: Name of the step.
            commit_1: A commit that should be an ancestor of commit_2.
            commit_2: A commit we are checking ancestor against.

        Returns:
            True if commit_1 is ancestor of commit_2, otherwise False.

        Raises:
            StepFailure: git command returns exit code >=2.
        """
        args = ["merge-base", "--is-ancestor", commit_1, commit_2]
        return (
            self(
                step_name, *args, timeout=self.LOCAL_OPERATION_TIMEOUT, ok_ret=(0, 1)
            ).retcode
            == 0
        )

    def reset(
        self,
        ref: str,
        step_name: str = "git reset",
        hard: bool = False,
    ) -> step_data.StepData:
        """Reset current HEAD to specified ref.

        Args:
            ref: Ref to merge locally.
            step_name: Name of the step.
            hard: Reset index and working tree.
        """
        args = ["reset"]
        if hard:
            args.append("--hard")
        args.append(ref)
        return self(step_name, *args, timeout=self.REMOTE_OPERATION_TIMEOUT)

    def restore(
        self,
        pathspec: str | config_types.Path,
        staged: bool = True,
        step_name: str = "git restore",
    ) -> step_data.StepData:
        """Restore working tree files.

        Args:
            pathspec: Pathspec to restore.
            staged: Whether to restore the index.
            step_name: Name of the step.
        """
        args: list[str | config_types.Path] = ["restore"]
        if staged:
            args.append("--staged")
        args.append(pathspec)
        return self(step_name, *args, timeout=self.REMOTE_OPERATION_TIMEOUT)

    def get_default_remote_branch(
        self,
        url: str,
        step_name: str = "git ls-remote --symref HEAD",
        step_test_data: Callable[[], recipe_test_api.StepTestData] | None = None,
    ) -> str:
        """Get default remote branch.

        Args:
            step_name: Name of the step.
            url: Remote repository URL.
            step_test_data: Callback returning test data.

        Returns:
            Full name of ref, often including "refs/heads/".
        """
        if not step_test_data:
            step_test_data = lambda: self._stream_output_text(
                "ref: refs/heads/main HEAD\nh3ll0 HEAD"
            )
        step = self(
            step_name,
            "ls-remote",
            "--symref",
            url,
            "HEAD",
            timeout=self.LOCAL_OPERATION_TIMEOUT,
            stdout=self.m.raw_io.output_text(),
            step_test_data=step_test_data,
        )
        for line in step.stdout.splitlines():
            line = line.strip()
            if line.startswith("ref:"):
                return line.split()[1]
        raise ValueError(f"expected 'ref:' line in {step.stdout!r}")  # pragma: no cover

    def get_all_remote_branch_heads(
        self,
        url: str,
        branch: str | None = None,
        step_name: str = "git ls-remote",
        step_test_data: Callable[[], recipe_test_api.StepTestData] | None = None,
    ) -> dict[str, str]:
        """Get remote branch head(s).

        If branch is specified, the number of entries returned will be either
        one or zero, depending if a branch with the name `branch` is found.

        Args:
            url: Remote repository URL.
            branch: The branch name to pass into `git ls-remote`.
            step_name: Name of the step.
            step_test_data: Callback returning test data.

        Returns:
            A mapping between branch(es) and their HEAD commit SHA1s.
        """
        if not step_test_data:
            step_test_data = lambda: self._stream_output_text(
                f"h3ll0\trefs/heads/{branch}"
                if branch
                else "h3ll0\trefs/heads/main\nh3ll01\trefs/heads/custom_branch"
            )
        args = ["ls-remote", "--heads", url] + ([branch] if branch else [])
        step = self(
            step_name,
            *args,
            timeout=self.REMOTE_OPERATION_TIMEOUT,
            stdout=self.m.raw_io.output_text(),
            step_test_data=step_test_data,
            trace=False,
        )
        stdout = step.stdout.strip()
        step.presentation.logs["stdout"] = stdout
        heads = [line.split() for line in stdout.split("\n")] if stdout else []
        # Build a dictionary of names to commit SHA1s.
        return {name: rev for rev, name in heads}

    def get_remote_branch_head(
        self,
        url: str,
        branch: str,
        step_name: str = "git ls-remote",
        step_test_data: Callable[[], recipe_test_api.StepTestData] | None = None,
    ) -> str:
        """Get remote branch head.

        If the branch does not exist remotely, return empty string.

        Args:
            url: Remote repository URL.
            branch: Branch name.
            step_name: Name of the step.
            step_test_data: Callback returning test data.

        Returns:
            HEAD commit SHA1 if it exists, otherwise empty string.
        """
        # Query branch name to head.
        heads = self.get_all_remote_branch_heads(
            url, branch=branch, step_name=step_name, step_test_data=step_test_data
        )

        # Get branch hash or empty string if it doesn't exist. This assumes that
        # heads has a maxiumum of 1 entry since `branch` is passed in.
        return next(iter(heads.values()), "")

    def get_remote_ref(
        self,
        url: str,
        ref: str,
        step_name: str = "git ls-remote",
        step_test_data: Callable[[], recipe_test_api.StepTestData] | None = None,
    ) -> str:
        """Get the commit SHA1 for an arbitrary remote ref (e.g. refs/changes/...).

        Unlike `get_remote_branch_head`, this does not pass `--heads`, so it
        works for non-branch refs such as Gerrit change refs. If the ref does
        not exist remotely, return empty string.

        Args:
            url: Remote repository URL.
            ref: Ref name to pass to `git ls-remote`.
            step_name: Name of the step.
            step_test_data: Callback returning test data.

        Returns:
            Commit SHA1 if the ref exists, otherwise empty string.
        """
        if not step_test_data:
            step_test_data = lambda: self._stream_output_text(f"h3ll0\t{ref}")
        step = self(
            step_name,
            "ls-remote",
            url,
            ref,
            timeout=self.REMOTE_OPERATION_TIMEOUT,
            stdout=self.m.raw_io.output_text(),
            step_test_data=step_test_data,
            trace=False,
        )
        stdout = step.stdout.strip()
        step.presentation.logs["stdout"] = stdout
        if not stdout:
            return ""
        return stdout.split()[0]

    def get_remote_tag(
        self,
        url: str,
        tag: str,
        step_name: str = "get remote tag",
        step_test_data: Callable[[], recipe_test_api.StepTestData] | None = None,
    ) -> str:
        """Get remote tag commit.

        If the tag does not exist remotely, return empty string.

        Args:
            step_name: Name of the step.
            url: Remote repository URL.
            tag: Git tag.
            step_test_data: Callback returning test data.

        Returns:
            tag's commit SHA1 if it exists, otherwise empty string.
        """
        if not step_test_data:
            step_test_data = lambda: self._stream_output_text(f"tagcommit  {tag}")
        tag_output = self(
            step_name,
            "ls-remote",
            "--tags",
            url,
            tag,
            timeout=self.REMOTE_OPERATION_TIMEOUT,
            stdout=self.m.raw_io.output_text(),
            step_test_data=step_test_data,
        ).stdout.strip()
        # Parse out the commit SHA1.
        return tag_output.split()[0] if tag_output else tag_output

    def read_commit_footer(
        self, commit_msg: str, footer: str, sep: str | Sequence[str] = (": ",)
    ) -> str | None:
        """Given a commit message, parse a footer value from it.

        Only the last paragraph of the commit message is considered, for
        consistency with `git interpret-trailers`. Code that needs to be more
        flexible about the location of a footer should not use this function.

        If there are multiple footers with the same key, returns the last one.

        Args:
            commit_msg (str): The commit message to parse.
            footer (str): The name of the footer to parse, e.g. "Change-Id".
            sep (str or seq(str)): The separator between footer name and footer value.
                If multiple separators are allowed (e.g. "=" and ": "), they
                can be passed as a list.

        Returns: The footer value if the footer was found in the commit
        message, otherwise None.
        """
        values = self.read_commit_footer_multi(commit_msg, footer, sep)
        if not values:
            return None
        return values[-1]

    def read_commit_footer_multi(
        self, commit_msg: str, footer: str, sep: str | Sequence[str] = (": ",)
    ) -> list[str]:
        """Like read_commit_message_footer but respects multiple values.

        Footer values are returned in the same order that they appear in the
        commit message.
        """
        seps: Sequence[str] = [sep] if isinstance(sep, str) else sep

        possible_prefixes = [footer + s for s in seps]

        last_paragraph = commit_msg.rstrip().split("\n\n")[-1].lstrip()

        values = []
        for line in last_paragraph.splitlines():
            for prefix in possible_prefixes:
                if line.startswith(prefix):
                    values.append(line.removeprefix(prefix).strip())

        return values

    Remote = collections.namedtuple("Remote", "name url")

    def get_remotes(self) -> list[Remote]:
        """Get the remotes configured for a repository."""

        lines = self.config(
            "--get-regexp",
            "^remote.*",
            step_name="get remotes",
            stdout=self.m.raw_io.output_text(),
            step_test_data=lambda: self._stream_output_text(
                "remote.origin.url https://fuchsia.googlesource.com/fuchsia\n"
                "remote.origin.url https://fuchsia.googlesource.com/fuchsia\n"
                "remote.mirror.url https://fuchsia.googlesource.com/mirror\n"
                "remote.mirror.url https://fuchsia.googlesource.com/mirror\n"
            ),
        ).stdout.splitlines()
        remotes = []
        for line in lines:
            match = re.search(r"^remote.([^.]*).url\s+(.+)\s*$", line)
            if match:
                remotes.append(self.Remote(name=match.group(1), url=match.group(2)))
        return remotes

    def list_submodules(
        self, test_data: str | None = None
    ) -> dict[str, dict[str, str]]:
        """Parses .gitmodules to return a dict of submodule names to respective url's and paths."""
        step_test_data = lambda: self._stream_output_text(test_data)

        lines = self.config(
            "--list",
            "--file",
            ".gitmodules",
            step_name="list submodules",
            stdout=self.m.raw_io.output_text(),
            step_test_data=step_test_data,
        ).stdout.splitlines()

        submodule_dict: dict[str, dict[str, str]] = {}

        for line in lines:
            line = line.strip()
            key, value = line.split("=")
            key = key.removeprefix("submodule.")
            submodule_name, field_name = key.rsplit(".", 1)
            submodule_info = submodule_dict.setdefault(submodule_name, {})
            submodule_info[field_name] = value

        return submodule_dict

    def _stream_output_text(self, data: str | None) -> recipe_test_api.StepTestData:
        assert self.m.raw_io.test_api is not None
        return self.m.raw_io.test_api.stream_output_text(data)
