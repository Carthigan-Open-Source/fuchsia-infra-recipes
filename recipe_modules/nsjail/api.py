# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import collections
import functools
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from recipe_engine import config_types, recipe_api, recipe_test_api

if TYPE_CHECKING:
    from . import DEPS

NSJAIL_PKG = "infra/3pp/tools/nsjail/${platform}"


class NsjailCmdBuilder:
    """NsjailCmdBuilder builds a command to run an nsjail sandbox."""

    def __init__(
        self,
        api: DEPS,
        bin_path: config_types.Path,
        dumb_init_path: config_types.Path,
    ) -> None:
        self._api = api

        self._path_parts = collections.deque()
        self._bin_path = bin_path
        self._dumb_init_path = str(dumb_init_path)
        self._ro_mounts: list[str | config_types.Path] = [self._dumb_init_path]
        self._rw_mounts: list[str | config_types.Path] = []
        self._symlinks = {}
        self._env = {}

    def _prepend_to_path(self, val: str | config_types.Path) -> None:
        self._path_parts.appendleft(val)

    def build(self, subcmd: Sequence[str | config_types.Path]) -> list[Any]:
        """
        Build an nsjail command that wraps the given subcmd.

        Args:
            subcmd (list[str]): The subcommand to run inside the sandbox.

        Returns: A command, which takes the form list[str].
        """
        cmd = [
            self._bin_path,
            # nsjail should forward signals sent by the recipe to the subprocess
            # so the subprocess can clean up gracefully when the step times out.
            "--forward_signals",
            # Disable some of the lesser used namespaces.
            "--disable_clone_newipc",
            "--disable_clone_newuts",
            "--disable_clone_newcgroup",
            # Disable rlimits because our builds are single-tenant and can
            # safely use all of the system resources.
            "--disable_rlimits",
            # Create tmpfs at /dev/shm. It seems that Python's multiprocessing
            # module relies on it for IPC in Debian 12.
            "--mount",
            "none:/dev/shm:tmpfs:",
            # Increase the time limit to 12 hours.
            "--time_limit",
            "43200",
            "--log",
            # Direct nsjail output to a separate log to avoid mixing it in with
            # output of the underlying command.
            self._api.raw_io.output_text(name="nsjail_log", add_output_log=True),
        ]

        # Use an OrderedDict to remove PATH duplicates while preserving order.
        deduped_path_parts = collections.OrderedDict.fromkeys(
            map(str, self._path_parts)
        )
        self._env["PATH"] = ":".join(deduped_path_parts.keys())

        # Create a tmpdir for use by this sandbox.
        # Ideally, we would just use a tmpfs, but nsjail limits the size of
        # a tmpfs mount to ~16MB, and we write far more than that to the
        # directory.
        tmp = self._api.path.mkdtemp("tmp")
        cmd.extend(["--bindmount", f"{tmp}:/tmp"])
        self._env["TMPDIR"] = "/tmp"

        # We need to sort mounts to make sure that we mount parent directories
        # before mounting their children. This must be done regardless of
        # whether the mount point is rw or ro.
        is_writable = {}
        for m in self._ro_mounts:
            is_writable[m] = False
        for m in self._rw_mounts:
            assert m not in is_writable, (
                f"path cannot be both read-only and read-write: {m}"
            )
            is_writable[m] = True

        for m, writable in sorted(is_writable.items()):
            if writable:
                cmd.extend(["--bindmount", m])
            else:
                cmd.extend(["--bindmount_ro", m])

        # We sort the dictionaries to maintain stable ordering.
        for k, v in sorted(self._symlinks.items()):
            cmd.extend(["--symlink", f"{k}:{v}"])

        for k, v in sorted(self._env.items()):
            assert isinstance(v, (str, config_types.Path)), repr(v)
            v = str(v).replace("$tmpdir", "/tmp")
            cmd.extend(["--env", f"{k}={v}"])

        # Pass through $LANG unmodified. Bazel requires a UTF-8 locale to
        # support Unicode filenames. Without this, it defaults to US-ASCII and
        # warns about unsupported encoding. We pass it through unconditionally
        # for all nsjail invocations because there's little harm in doing so.
        cmd.extend(["--env", "LANG"])

        cmd.append("--")
        cmd.append(self._dumb_init_path)
        cmd.extend(subcmd)
        return cmd

    def add_ro_mounts(self, mounts: Iterable[str | config_types.Path]) -> None:
        """
        Adds a set of read-only mounts to the sandbox.

        Args:
            mounts (list[str]): A list of paths to mount read-only.
        """
        self._ro_mounts.extend(mounts)

    def add_rw_mounts(self, mounts: Iterable[str | config_types.Path]) -> None:
        """
        Adds a set of read-write mounts to the sandbox.

        Args:
            mounts (list[str]): A list of paths to mount read-write.
        """
        self._rw_mounts.extend(mounts)

    def add_env_vars(self, env_vars: Mapping[str, str | config_types.Path]) -> None:
        """
        Adds a set of environment variables to add to the sandbox.

        Args:
            env_vars (dict{str: str}): A map of key:value pairs.
        """
        self._env.update(env_vars)

    def add_symlinks(self, symlinks: Mapping[str, str]) -> None:
        """
        Adds a set of symlinks to add to the sandbox.

        Args:
            symlinks (dict{str: str}): A map of target:link_name pairs to
                symlink in the sandbox.
        """
        self._symlinks.update(symlinks)

    def add_luci_git(self) -> None:
        """
        Adds the paths containing the git wrapper and git binary provisioned
        by LUCI environments to the sandbox.
        """
        paths = self._api.nsjail._which(
            "find all git binaries",
            "git",
            include_all=True,
        )
        # Only mount if this is not system git.
        paths = [p for p in paths if not p.startswith(("/usr/bin", "/bin"))]
        for p in paths:
            self._mount_git_and_exec_path(p)

    def add_linux_tools(self) -> None:
        """
        Adds a set of linux tools we expect most programs in infra to use.
        """
        tools = [
            "awk",
            "basename",
            "cat",
            "chmod",
            "cmp",
            "comm",
            "cp",
            "cut",
            "date",
            "diff",
            "dirname",
            "egrep",
            "env",
            "expr",
            "file",
            "find",
            "git",
            "grep",
            "gzip",
            "head",
            "ldd",
            "ln",
            "ls",
            "mkdir",
            "mktemp",
            "mv",
            "readlink",
            "realpath",
            "rm",
            "sed",
            "sort",
            "stat",
            "tail",
            "tar",
            "tee",
            "touch",
            "tr",
            "uname",
            "wc",
            "which",
        ]
        mounts = [
            # We special case bash here because the fuchsia build often hardcodes
            # /bin/bash in shebangs.
            "/bin/bash",
            # Python complains bitterly about no root certificates because the
            # Chromium-built Python has a log to stderr if it can't find any
            # well-know root certificate bundle [1]. Whether or not Python has
            # access to the root certificate bundle is irrelevant for the most
            # part as there is no internet access generally, but we provide it
            # to placate the warnings.
            #
            # [1] https://source.corp.google.com/chromium_infra/3pp/cpython_common/ssl_suffix.py;l=214
            "/etc/ssl/certs/ca-certificates.crt",
            # These are required for bash to work.
            "/lib",
            "/lib64",
            # Required for locales (e.g. C.UTF-8) to be recognized.
            "/usr/lib/locale",
        ]
        # The set of directories to add to PATH.
        path_additions = {"/bin"}

        tool_paths = self._api.nsjail._which(
            "find tool paths",
            *tools,
            test_output_lines=[f"/usr/bin/{tool}" for tool in tools],
        )
        for tool_path in tool_paths:
            if self._api.path.basename(tool_path) == "git":
                self._mount_git_and_exec_path(tool_path)
            else:
                mounts.append(tool_path)
                path_additions.add(str(self._api.path.dirname(tool_path)))

        self.add_ro_mounts(mounts)

        # Sort and add all path additions.
        for p in sorted(path_additions):
            self._prepend_to_path(p)

    def _mount_git_and_exec_path(self, git_path: str) -> None:
        self.add_ro_mounts([git_path])
        self._prepend_to_path(self._api.path.dirname(git_path))
        # Just mounting `git` is not sufficient because many Git subcommands
        # (e.g. `git-upload-pack`, `git-remote-https`) are separate binaries
        # located in Git's exec-path. Under the hood, Git executes these
        # binaries when subcommands are invoked, so the entire exec-path
        # directory must be mounted and added to PATH.
        exec_path = self._api.nsjail._get_git_exec_path(git_path)
        self.add_ro_mounts([exec_path])
        self._prepend_to_path(exec_path)


class NsjailApi(recipe_api.RecipeApi):
    """NsjailApi allows callers to run steps in lightweight sandboxes."""

    m: DEPS

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # Cache repeated calls to `_which()`.
        self._which_cache = {}

    @functools.cached_property
    def tool_metadata(self) -> tuple[str, str]:
        version = self.m.cipd_ensure.get_packages(
            "read nsjail package",
            self.resource("nsjail/cipd.ensure"),
            test_data=f"{NSJAIL_PKG} version:pinned-version",
        )[NSJAIL_PKG]
        return NSJAIL_PKG, version

    @property
    def _nsjail_tool(self) -> config_types.Path:
        """Fetch and provision nsjail from CIPD."""
        return self.m.cipd_ensure(
            self.resource("nsjail/cipd.ensure"),
            NSJAIL_PKG,
        )

    @property
    def _dumb_init_tool(self) -> config_types.Path:
        """Fetch and provision dumb_init from CIPD."""
        return self.m.cipd_ensure(
            self.resource("dumb_init/cipd.ensure"),
            "fuchsia/infra/dumb_init/${platform}",
        )

    def sandboxed_cmd(
        self,
        cmd: Sequence[str | config_types.Path],
        env: Mapping[str, str | config_types.Path] | None = None,
        symlinks: Mapping[str, str] | None = None,
        ro_mounts: Iterable[str | config_types.Path] | None = None,
        rw_mounts: Iterable[str | config_types.Path] | None = None,
        use_linux_tools: bool = False,
        use_luci_git: bool = False,
    ) -> list[Any]:
        """
        Constructs and returns a cmd that runs the given cmd in a sandbox.

        Args:
            cmd (list[str]): The command to run inside the sandbox.
            env (dict{str: str}): A map of key:value pairs to add to the env.
            symlinks (dict{str: str}): A map of target:link_name pairs to add
                to the sandbox.
            ro_mounts (list[str]): A list of read-only mounts.
            rw_mounts (list[str]): A list of read-write mounts.
            use_linux_tools (bool): Whether to mount a canonical set of linux
                system tools.
            use_luci_git (bool): Whether to mount the git wrapper provisioned
                by LUCI.

        Returns: The nsjail command that instantiates the sandbox.
        """
        b = NsjailCmdBuilder(self.m, self._nsjail_tool, self._dumb_init_tool)
        if env:
            b.add_env_vars(env)
        if symlinks:
            b.add_symlinks(symlinks)
        if ro_mounts:
            b.add_ro_mounts(ro_mounts)
        if rw_mounts:
            b.add_rw_mounts(rw_mounts)
        if use_linux_tools:
            b.add_linux_tools()
        if use_luci_git:
            b.add_luci_git()
        return b.build(cmd)

    def _which(
        self,
        name: str,
        *tools: str,
        include_all: bool = False,
        test_output_lines: Sequence[str] = (),
    ) -> list[str]:
        """Look up the absolute paths to executables on $PATH."""
        cmd = ["which"]
        if include_all:
            cmd.append("-a")
        cmd.extend(tools)

        cache_key = tuple(cmd)
        if cache_key not in self._which_cache:
            output = self.m.step(
                name,
                cmd,
                stdout=self.m.raw_io.output_text(),
                step_test_data=lambda: cast(
                    recipe_test_api.RecipeTestApi, self.m.raw_io.test_api
                ).stream_output_text("\n".join(test_output_lines) + "\n"),
            ).stdout.strip()
            self._which_cache[cache_key] = [
                l
                for l in output.splitlines()
                if l  # Filter empty lines.
            ]
        return self._which_cache[cache_key]

    @functools.cache
    def _get_git_exec_path(self, git_path: str) -> str:
        return self.m.step(
            f"git exec-path ({git_path})",
            [git_path, "--exec-path"],
            stdout=self.m.raw_io.output_text(),
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.raw_io.test_api
            ).stream_output_text("/usr/lib/git-core\n"),
        ).stdout.strip()
