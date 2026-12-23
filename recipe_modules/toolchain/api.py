# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import collections
import dataclasses
import re
from collections.abc import Iterable, Mapping, Sequence
from functools import cached_property
from typing import TYPE_CHECKING, Any, cast

from google.protobuf import json_format as jsonpb, struct_pb2

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)

if TYPE_CHECKING:
    from . import DEPS


@dataclasses.dataclass(frozen=True, kw_only=True)
class CheckoutOverride:
    """CAS override and optional source metadata for a custom checkout.

    Attributes:
        cas_digest: Non-empty CAS digest of the prebuilt package.
        cas_instance: Optional CAS instance containing `cas_digest` (defaults
            to the current build's CAS instance when unset).
        git_repository: Optional source repository URL to publish under a
            top-level informational property of the same checkout field name.
        git_revision: Optional source revision to publish under a top-level
            informational property of the same checkout field name.
    """

    cas_digest: str
    cas_instance: str | None = None
    git_repository: str | None = None
    git_revision: str | None = None

    def __post_init__(self) -> None:
        assert self.cas_digest, "cas_digest must not be empty"


@dataclasses.dataclass(frozen=True, kw_only=True)
class CheckoutOverrides:
    """Custom prebuilts to override in `$fuchsia/checkout` for a triggered build.

    Field names must match the `CustomCheckout` fields on
    `recipe_modules.fuchsia.checkout.InputProperties`.
    """

    clang_toolchain: CheckoutOverride | None = None
    gcc_toolchain: CheckoutOverride | None = None
    qemu: CheckoutOverride | None = None
    rust_toolchain: CheckoutOverride | None = None
    pgo_profile: CheckoutOverride | None = None

    def items(self) -> list[tuple[str, CheckoutOverride]]:
        return [
            (field.name, value)
            for field in dataclasses.fields(self)
            if (value := getattr(self, field.name)) is not None
        ]


class ToolchainApi(recipe_api.RecipeApi):
    """Helpers for building Fuchsia toolchains."""

    m: DEPS

    CheckoutOverride = CheckoutOverride
    CheckoutOverrides = CheckoutOverrides

    # Maps a platform string in our infrastructure (<os>-<arch>) to the triple
    # for that platform.
    PLATFORM_TO_TRIPLE = {
        "linux-amd64": "x86_64-unknown-linux-gnu",
        "linux-arm64": "aarch64-unknown-linux-gnu",
        "linux-riscv64": "riscv64-unknown-linux-gnu",
        "mac-amd64": "x86_64-apple-darwin",
        "mac-arm64": "arm64-apple-darwin",
        "windows-amd64": "x86_64-pc-windows-msvc",
    }

    def strip_runtimes(
        self,
        name: str,
        spec: Sequence[Mapping[str, Any]],
        path: config_types.Path,
        build_id_subpath: str,
        readelf: config_types.Path,
        dump_syms: config_types.Path | None = None,
        objcopy: config_types.Path | None = None,
        dist: config_types.Path | str | None = None,
    ) -> None:
        """Prepares runtimes for deployment and generates a runtime.json file.

        Given a spec in the schema of runtime.json, does the following:

        - Strips the runtime binaries (optional)
        - Creates the .build-id repo (optional)
        - Creates the breakpad .sym file and places in .build-id (optional)

        The path to the debug binary and (optional) sym file are then
        included in the final runtime.json output, which is saved to a file.

        Args:
            name (str): Step name.
            spec (list): The runtime spec.
                //zircon/public/gn/toolchain/clang.gni:clang_runtime sets the
                schema. "dist" keys may optionally be a glob pattern matching
                exactly one file. "soname", "debug", and "breakpad" keys will
                be filled in.
            path (Path): The path where runtime.json will be generated.
            build_id_subpath (str): The subpath relative to path where the
                build-id repo lives.
            readelf (Path): The path to a readelf binary.
            dump_syms (Path or None): An optional path to dump_syms for
                generating Breakpad symbols.
            objcopy (Path or None): An optional path to llvm-objcopy for
                stripping the supplied runtimes. The .build-id repo is
                populated for you if this is supplied.
            dist (Path or None): An optional subpath relative to path where
                fully-stripped binaries will be generated. If not specified,
                the binaries will be fully-stripped in-place.
        """
        runtimes_args = [
            "--dir",
            path,
            "--build-id-repo",
            build_id_subpath,
            "--readelf",
            readelf,
        ]
        if dump_syms:
            runtimes_args += ["--dump_syms", dump_syms]
        if objcopy:
            runtimes_args += ["--objcopy", objcopy]
        if dist:
            runtimes_args += ["--dist", dist]
        self.m.step(
            name,
            cmd=[
                "vpython3",
                self.resource("runtimes.py"),
            ]
            + runtimes_args,
            stdin=self.m.json.input(spec),
            stdout=self.m.json.output(
                leak_to=path / "runtime.json", name="runtime.json"
            ),
        )

    def trigger_toolchain_build(
        self,
        toolchain_name: str,
        builders: Iterable[str] | struct_pb2.ListValue,
        gitiles_repository: str | None = None,
        gitiles_revision: str | None = None,
        gitiles_ref: str = "refs/heads/main",
        properties: Mapping[str, Any] | None = None,
        bucket: str | None = None,
        git_repository_info: str | None = None,
        git_revision_info: str | None = None,
        step_name: str | None = None,
        use_trigger: bool = False,
        trigger_project: str = "fuchsia",
    ) -> list[build_pb2.Build] | None:
        """Schedules a build of LLVM with newly built clang, but
        don't wait for it to finish.

        Required args:
            toolchain_name (str): The name of the build property used for
                overriding the toolchain.
            builders ([str]): List of builders to schedule.

        Optional args:
            gitiles_repository (str): URL of the gitiles repository for this toolchain.
            gitiles_revision (str): Hash of the toolchain commit in the gitiles repository.
            gitiles_ref (str): Git refs to use when using emit_trigger to trigger a builder.
            properties ({str:str}): properties passed to the next builder.
            bucket (str): The build bucket the builders are in. By default
                it is inherited from the parent build.
            git_repository_info (str): String to publish under the
                git_repository property of the build. For informational
                purposes. Defaults to gitiles_repository.
            git_revision_info (str): String to publish under the
                git_revision property of the build. For informational purposes.
                Defaults to gitiles_revision.
            use_trigger (bool): When set to False, the build task will
                be scheduled using `buildbucket.schedule` function, which will
                guarantee the task will be run with the inputs provided as
                long as the resources permit. When set to True, the build task
                will be scheduled using `scheduler.emit_trigger`. The trigger
                will be queued. If a builder is available, it will always pick
                up the latest trigger from the queue to run it and clear the
                queue. This allows the builder to always run the latest task
                but not guarantee all the scheduled task will be fulfilled.
            trigger_project (str): Project name to use when emitting a
                trigger for a builder. Default to "fuchsia"
        """
        if git_repository_info is None:
            git_repository_info = gitiles_repository
        if git_revision_info is None:
            git_revision_info = gitiles_revision

        final_properties = {
            toolchain_name: {
                # Purely for informational purposes; not consumed by
                # any recipe or recipe module.
                "git_repository": git_repository_info,
                "git_revision": git_revision_info,
            },
        }

        if properties:
            final_properties.update(properties)

        resolved_bucket = bucket or self.m.buildbucket.INHERIT

        # For some reasons, when the buildbucket api is called from a shadow
        # build without gitiles_commit section, by default, it will put a Fuchsia
        # integration gitile_commit into it and causing issues with indexing on
        # the dashboard.
        # Following code work around this issue by explicitly set gitiles_commit.
        # TODO: Delete the debug output once we learned the gitiles_commit behavior
        # in production.
        b = self.m.buildbucket.build
        gitiles_commit = (
            b.input.gitiles_commit if b.input.HasField("gitiles_commit") else None
        )
        if gitiles_commit:
            self.m.step.empty(
                name="gitiles",
                step_text=f"inherited gitiles_commit is {gitiles_commit.host}/{gitiles_commit.project}",
            )
        if gitiles_repository and gitiles_revision:
            gitiles_commit = common_pb2.GitilesCommit(
                host=gitiles_repository.split("://")[1].split("/")[0],
                project=gitiles_repository.split("://")[1].split("/", 1)[1],
                id=gitiles_revision,
                ref="refs/heads/main",
            )
        if use_trigger:
            assert gitiles_repository is not None
            return self.m.scheduler.emit_trigger(
                self.m.scheduler.BuildbucketTrigger(
                    properties=final_properties,
                    tags={
                        "buildset": f"commit/gitiles/{gitiles_repository.split('://')[1]}/+/{gitiles_revision}",
                        "gitiles_ref": gitiles_ref,
                    },
                ),
                project=trigger_project,
                jobs=[f"{resolved_bucket}-{builder}" for builder in builders],
                step_name=step_name,
            )

        return self.m.buildbucket.schedule(
            [
                self.m.buildbucket.schedule_request(
                    str(builder),
                    properties=final_properties,
                    swarming_parent_run_id=self.m.swarming.task_id,
                    bucket=resolved_bucket,
                    can_outlive_parent=True,
                    # Led runs will not have correct buildsets.
                    # Constructs a new one from checkout info.
                    inherit_buildsets=False,
                    gitiles_commit=(
                        gitiles_commit
                        if gitiles_commit is not None
                        else self.m.buildbucket.INHERIT
                    ),
                )
                for builder in builders
            ],
            include_sub_invs=False,
            step_name=step_name,
        )

    def trigger_next_stage(
        self,
        toolchain_name: str,
        builders: Sequence[str] | struct_pb2.ListValue | None,
        bucket: str | None = None,
        properties: Mapping[str, Any] | None = None,
        gitiles_repository: str | None = None,
        gitiles_revision: str | None = None,
        git_repository_info: str | None = None,
        git_revision_info: str | None = None,
        cas_digest: str | None = None,
        cas_property_prefix: str = "",
        step_name: str = "schedule next stage toolchain build",
    ) -> list[build_pb2.Build] | None:
        """Schedules next-stage toolchain builders.

        When `gitiles_repository` and `gitiles_revision` are omitted, the
        scheduled builds inherit `gitiles_commit` from the current build so
        that every stage of the waterfall is attributed to the same root
        commit.

        Args:
            toolchain_name: Name of the toolchain for the informational
                property on the triggered build.
            builders: Builders to schedule. Does nothing if empty or None.
            bucket: Buildbucket bucket for the triggered builders. Defaults to
                inheriting the current build's bucket.
            properties: Extra properties to pass to the next-stage builders.
            gitiles_repository: Optional Gitiles repository URL to set as the
                triggered builds' `gitiles_commit`.
            gitiles_revision: Optional Git revision to set as the triggered
                builds' `gitiles_commit`.
            git_repository_info: Informational repository URL published under
                `properties[toolchain_name]`. Defaults to `gitiles_repository`.
            git_revision_info: Informational revision published under
                `properties[toolchain_name]`. Defaults to `gitiles_revision`.
            cas_digest: Optional CAS digest of the built toolchain to pass to
                the next-stage builders along with the current CAS instance,
                under `<cas_property_prefix>cas_digest` and
                `<cas_property_prefix>cas_instance`.
            cas_property_prefix: Prefix for the CAS properties when
                `cas_digest` is set (e.g. `"rust_"`).
            step_name: Name of the buildbucket schedule step.
        """
        if not builders:
            return None
        assert not cas_property_prefix or cas_digest, (
            "cas_property_prefix requires cas_digest"
        )
        assert bool(gitiles_repository) == bool(gitiles_revision), (
            "gitiles_repository and gitiles_revision must be set together"
        )
        trigger_properties = dict(properties or {})
        if cas_digest:
            trigger_properties[f"{cas_property_prefix}cas_digest"] = cas_digest
            trigger_properties[f"{cas_property_prefix}cas_instance"] = (
                self.m.cas.instance
            )
        return self.trigger_toolchain_build(
            toolchain_name=toolchain_name,
            builders=builders,
            gitiles_repository=gitiles_repository,
            gitiles_revision=gitiles_revision,
            properties=trigger_properties or None,
            bucket=bucket,
            git_repository_info=git_repository_info,
            git_revision_info=git_revision_info,
            step_name=step_name,
        )

    def trigger_build(
        self,
        gitiles_repository: str,
        gitiles_revision: str,
        checkout_overrides: CheckoutOverrides,
        builders: Iterable[str] | struct_pb2.ListValue,
        gitiles_ref: str = "refs/heads/main",
        fuchsia_host: str = "fuchsia.googlesource.com",
        fuchsia_project: str = "integration",
        fuchsia_ref: str = "refs/heads/releases/canary",
        step_name: str | None = None,
    ) -> None:
        """Schedules a build of Fuchsia with overridden custom checkouts.

        Required args:
            gitiles_repository (str): URL of the gitiles repository for the
                triggering buildset tag.
            gitiles_revision (str): Hash of the commit in the gitiles
                repository for the triggering buildset tag.
            checkout_overrides (CheckoutOverrides): Custom prebuilts to
                override in `$fuchsia/checkout`.
            builders ([str]): List of builders to schedule, prefixed with
                '<project>/'.
        Optional args:
            gitiles_ref (str): Git ref for the triggering gitiles_ref tag.
                Default "refs/heads/main".
            fuchsia_host (str): Hostname of the Fuchsia git server.
            fuchsia_project (str): Name of the project repository to build.
            fuchsia_ref (str): Git ref of the project to build.
            step_name (str): Name of the emit_trigger step.
        """
        # TODO(43620): It's possible some of this knowledge needs to go in
        # api.build. Ideally the list of bots to test for each toolchain
        # would be shared with/generated from fuchsia.star directly.

        fuchsia_rev = self.m.git.get_remote_branch_head(
            f"https://{fuchsia_host}/{fuchsia_project}", fuchsia_ref
        )

        builders_by_project = collections.defaultdict(list)
        for project_builder in builders:
            project, builder = str(project_builder).split("/")
            builders_by_project[project].append(builder)

        checkout_properties: dict[str, Any] = {
            "gitiles_commit": jsonpb.MessageToDict(
                common_pb2.GitilesCommit(
                    host=fuchsia_host,
                    project=fuchsia_project,
                    id=fuchsia_rev,
                    ref=fuchsia_ref,
                )
            ),
        }
        trigger_properties: dict[str, Any] = {
            "$fuchsia/checkout": checkout_properties,
        }
        for name, override in checkout_overrides.items():
            checkout_properties[name] = {
                "cas_digest": override.cas_digest,
                "cas_instance": override.cas_instance or self.m.cas.instance,
            }
            info = {
                key: value
                for key, value in (
                    ("git_repository", override.git_repository),
                    ("git_revision", override.git_revision),
                )
                if value
            }
            if info:
                # Purely for informational purposes; not consumed by any recipe
                # or recipe module.
                trigger_properties[name] = info

        for project in builders_by_project:
            self.m.scheduler.emit_trigger(
                self.m.scheduler.BuildbucketTrigger(
                    properties=trigger_properties,
                    tags={
                        "buildset": f"commit/gitiles/{gitiles_repository.split('://')[1]}/+/{gitiles_revision}",
                        "gitiles_ref": gitiles_ref,
                    },
                ),
                project=project,
                jobs=builders_by_project[project],
                step_name=step_name,
            )

    def read_clang_version_from_build(
        self,
        build_dir: config_types.Path,
        do_2stage: bool,
        is_instrumented: bool = False,
    ) -> str:
        step_result = self.m.file.read_text(
            "Version.inc",
            build_dir
            / "tools"
            / "clang"
            / (
                f"stage2{'-instrumented' if is_instrumented else ''}-bins/tools/clang"
                if do_2stage
                else ""
            )
            / "include"
            / "clang"
            / "Basic"
            / "Version.inc",
            test_data='#define CLANG_VERSION_STRING "8.0.0-rc1"',
        )
        m = re.search(r'CLANG_VERSION_STRING "([a-zA-Z0-9.-]+)"', step_result)
        assert m, "Cannot determine Clang version"
        return m.group(1)

    def generate_license(
        self,
        llvm_dir: config_types.Path,
        pkg_dir: config_types.Path,
        projects: Sequence[str],
        libxml2_src_dir: config_types.Path | None = None,
        zlib_src_dir: config_types.Path | None = None,
        boringssl_src_dir: config_types.Path | None = None,
        curl_src_dir: config_types.Path | None = None,
        ncurses_src_dir: config_types.Path | None = None,
        libedit_src_dir: config_types.Path | None = None,
        libffi_src_dir: config_types.Path | None = None,
        cpython_src_dir: config_types.Path | None = None,
        is_lldb: bool = False,
    ) -> None:
        license_args = ["--include"] + [
            llvm_dir / project / "LICENSE.TXT" for project in projects
        ]

        if not is_lldb:
            license_args.extend(
                [
                    "--extract",
                    llvm_dir.joinpath("polly", "lib", "External", "isl", "LICENSE"),
                    "-",
                ]
            )

        license_args.extend(
            [
                "--extract",
                llvm_dir.joinpath(
                    "llvm", "lib", "Support", "UnicodeNameToCodepointGenerated.cpp"
                ),
                "17-63",
            ]
        )
        if libxml2_src_dir:
            license_args.extend(
                [
                    "--extract",
                    libxml2_src_dir / "Copyright",
                    "-",
                ]
            )
        if zlib_src_dir:
            license_args.extend(
                [
                    "--extract",
                    zlib_src_dir / "zlib.h",
                    "4-22",
                ]
            )
        if boringssl_src_dir:
            license_args.extend(
                [
                    "--extract",
                    boringssl_src_dir / "LICENSE",
                    "-",
                ]
            )
        if curl_src_dir:
            license_args.extend(
                [
                    "--extract",
                    curl_src_dir / "COPYING",
                    "-",
                ]
            )

        if is_lldb:
            if ncurses_src_dir:
                license_args.extend(
                    [
                        "--extract",
                        ncurses_src_dir / "COPYING",
                        "-",
                    ]
                )
            if libedit_src_dir:
                license_args.extend(
                    [
                        "--extract",
                        libedit_src_dir / "COPYING",
                        "-",
                    ]
                )
            if libffi_src_dir:
                license_args.extend(
                    [
                        "--extract",
                        libffi_src_dir / "LICENSE",
                        "-",
                    ]
                )
            if cpython_src_dir:
                license_args.extend(
                    [
                        "--extract",
                        cpython_src_dir / "LICENSE",
                        "-",
                    ]
                )
        self.m.step(
            "generate license",
            cmd=["python3", self.resource("generate_license.py")] + license_args,
            stdout=self.m.raw_io.output_text(leak_to=pkg_dir / "LICENSE"),
        )

    def compiler_wrapper_flags(self) -> list[str]:
        return [
            "-DCMAKE_C_COMPILER_LAUNCHER={compiler_wrapper}",
            "-DCMAKE_CXX_COMPILER_LAUNCHER={compiler_wrapper}",
            "-DCMAKE_ASM_COMPILER_LAUNCHER={compiler_wrapper}",
        ]

    def zlib_deps_flags(
        self, deps_dir: config_types.Path, is_win: bool = False, prefix: str = ""
    ) -> list[str]:
        return [
            f"-D{prefix}LLVM_ENABLE_ZLIB=FORCE_ON",
            f"-D{prefix}ZLIB_INCLUDE_DIR={deps_dir.joinpath('include')}",
            f"-D{prefix}ZLIB_LIBRARY={deps_dir.joinpath('lib', 'zs.lib' if is_win else 'libz.a')}",
        ]

    def libxml2_deps_flags(
        self, deps_dir: config_types.Path, prefix: str = ""
    ) -> list[str]:
        return [
            f"-D{prefix}LLVM_ENABLE_LIBXML2=FORCE_ON",
            f"-D{prefix}LibXml2_ROOT={deps_dir.joinpath('lib', 'cmake', 'libxml2-2.9.10')}",
        ]

    def zstd_deps_flags(
        self, deps_dir: config_types.Path, prefix: str = ""
    ) -> list[str]:
        return [
            f"-D{prefix}LLVM_ENABLE_ZSTD=FORCE_ON",
            f"-D{prefix}zstd_DIR={deps_dir.joinpath('lib', 'cmake', 'zstd')}",
        ]

    def curl_deps_flags(
        self, deps_dir: config_types.Path, prefix: str = ""
    ) -> list[str]:
        return [
            f"-D{prefix}LLVM_ENABLE_CURL=FORCE_ON",
            f"-D{prefix}CURL_ROOT={deps_dir.joinpath('lib', 'cmake', 'CURL')}",
        ]

    def openssl_deps_flags(
        self, deps_dir: config_types.Path, prefix: str = ""
    ) -> list[str]:
        return [
            f"-D{prefix}OpenSSL_ROOT={deps_dir.joinpath('lib', 'cmake', 'OpenSSL')}",
        ]

    def httplib_deps_flags(
        self, deps_dir: config_types.Path, prefix: str = ""
    ) -> list[str]:
        return [
            f"-D{prefix}LLVM_ENABLE_HTTPLIB=FORCE_ON",
            f"-D{prefix}httplib_ROOT={deps_dir.joinpath('lib', 'cmake', 'httplib')}",
        ]

    def toolchain_lit_flags(
        self,
        resultdb_filename: str,
        max_test_session_time: int | None = 1800,
        max_single_test_time: int | None = 600,
        allow_empty_runs: bool = False,
        jobs: int | None = None,
        prefix: str = "",
    ) -> list[str]:
        lit_args = [f"--resultdb-output={resultdb_filename}", "-v"]
        if max_test_session_time:
            lit_args.append(f"--max-time={max_test_session_time}")
        if max_single_test_time:
            lit_args.append(f"--timeout={max_single_test_time}")
        if allow_empty_runs:
            lit_args.append("--allow-empty-runs")
        if jobs:
            lit_args.append(f"-j {jobs}")
        return [f"-D{prefix}LLVM_LIT_ARGS={' '.join(lit_args)}"]

    def toolchain_assertion_flags(self, props: Any, prefix: str = "") -> list[str]:
        options = []
        options.append(f"-D{prefix}LLVM_ENABLE_ASSERTIONS={props.enable_assertions}")
        options.append(f"-D{prefix}LLVM_ENABLE_BACKTRACES={props.enable_backtraces}")
        options.append(f"-D{prefix}LLVM_USE_SANITIZER={props.use_sanitizer}")
        return options

    def toolchain_ml_inliner_flags(
        self,
        model_dir: config_types.Path,
        tensorflow_path: str | config_types.Path,
        prefix: str = "",
    ) -> list[str]:
        return [
            f"-D{prefix}TENSORFLOW_AOT_PATH={tensorflow_path}",
            f"-D{prefix}LLVM_OVERRIDE_MODEL_HEADER_INLINERSIZEMODEL={model_dir.joinpath('InlinerSizeModel.h')}",
            f"-D{prefix}LLVM_OVERRIDE_MODEL_OBJECT_INLINERSIZEMODEL={model_dir.joinpath('InlinerSizeModel.o')}",
            f"-D{prefix}LLVM_RAEVICT_MODEL_PATH=none",
        ]

    def toolchain_host_linker_flags(
        self,
        platform: str,
        libcxx_a_path: str | config_types.Path | None = None,
        prefix: str = "",
        include_syslibs: bool = False,
    ) -> list[str]:
        options = []
        for mode in ["SHARED", "MODULE", "EXE"]:
            if platform == "linux":
                flag = "-static-libstdc++"
                if include_syslibs:
                    flag += " -ldl -lpthread"
                options.append(f"-D{prefix}CMAKE_{mode}_LINKER_FLAGS={flag}")
            elif platform == "mac":
                if libcxx_a_path:
                    options.append(
                        f"-D{prefix}CMAKE_{mode}_LINKER_FLAGS=-nostdlib++ {libcxx_a_path}"
                    )
        return options

    def toolchain_native_compiler_flags(
        self,
        platform: str,
        cc_path: str | config_types.Path,
        cxx_path: str | config_types.Path,
        sysroot_path: str | config_types.Path | None,
        libcxx_a_path: str | config_types.Path | None = None,
        prefix: str = "",
        include_asm: bool = False,
    ) -> list[str]:
        options = [
            f"-D{prefix}CMAKE_C_COMPILER={cc_path}",
            f"-D{prefix}CMAKE_CXX_COMPILER={cxx_path}",
        ]

        if include_asm:
            options.append(f"-D{prefix}CMAKE_ASM_COMPILER={cc_path}")

        if sysroot_path:
            sysroot_var = f"CMAKE_{'OSX_' if platform == 'mac' else ''}SYSROOT"
            options.append(f"-D{prefix}{sysroot_var}={sysroot_path}")

        if platform == "mac" and libcxx_a_path:
            options.extend(
                self.toolchain_host_linker_flags(platform, libcxx_a_path, prefix)
            )

        return options

    def linux_sysroot_flags(
        self,
        triples: Sequence[str],
        sysroot_path: str | config_types.Path,
        prefix: str = "",
    ) -> list[str]:
        flags = []
        for triple in triples:
            flags.append(f"-D{prefix}LINUX_{triple}_SYSROOT={sysroot_path}")
        return flags

    def default_target_sysroot_flags(
        self,
        linux_sysroot: str | config_types.Path,
        focal_sysroot: str | config_types.Path | None = None,
        fuchsia_sdk: str | config_types.Path | None = None,
        prefix: str = "",
    ) -> list[str]:
        triples = [
            "aarch64-unknown-linux-gnu",
            "armv7-unknown-linux-gnueabihf",
            "x86_64-unknown-linux-gnu",
            "i386-unknown-linux-gnu",
        ]
        options = self.linux_sysroot_flags(triples, linux_sysroot, prefix)

        # focal_sysroot implies riscv in our current setup.
        if focal_sysroot:
            options.extend(
                self.linux_sysroot_flags(
                    ["riscv64-unknown-linux-gnu"], focal_sysroot, prefix
                )
            )

        if fuchsia_sdk:
            options.append(f"-D{prefix}FUCHSIA_SDK={fuchsia_sdk}")

        return options

    def opencsd_deps_flags(
        self, deps_dir: config_types.Path, prefix: str = ""
    ) -> list[str]:
        return [
            f"-D{prefix}LLVM_ENABLE_OPENCSD=FORCE_ON",
            f"-D{prefix}OPENCSD_ROOT={deps_dir}",
        ]

    def toolchain_repo_flags(self) -> list[str]:
        return [
            "-DCLANG_REPOSITORY_STRING={llvm_repo}",
        ]

    def toolchain_lto_flags(
        self, lto_option: str = "{lto_option}", prefix: str = ""
    ) -> list[str]:
        return [
            f"-D{prefix}LLVM_ENABLE_LTO={lto_option}",
        ]

    def toolchain_base_flags(self, platform: str) -> list[str]:
        options = [
            "-DCMAKE_MAKE_PROGRAM={ninja}",
            "-DCMAKE_INSTALL_PREFIX={install_prefix}",
            "-DCMAKE_C_COMPILER={cc}",
            "-DCMAKE_CXX_COMPILER={cxx}",
            "-DCMAKE_ASM_COMPILER={cc}",
            "-DCMAKE_LINKER={ld}",
            "-DCMAKE_SYSROOT={target_sysroot}",
        ]

        options.extend(
            {
                "linux": [
                    "-DCMAKE_AR={ar}",
                    "-DCMAKE_NM={nm}",
                    "-DCMAKE_OBJCOPY={objcopy}",
                    "-DCMAKE_OBJDUMP={objdump}",
                    "-DCMAKE_RANLIB={ranlib}",
                    "-DCMAKE_READELF={readelf}",
                    "-DCMAKE_STRIP={strip}",
                ],
                "mac": [
                    "-DCMAKE_LIBTOOL={libtool}",
                    "-DCMAKE_LIPO={lipo}",
                    "-DCMAKE_AR={ar}",
                    "-DCMAKE_RANLIB={ranlib}",
                    "-DCMAKE_OSX_SYSROOT={target_sysroot}",
                ],
                "win": [
                    "-DCMAKE_AR={ar}",
                    "-DCMAKE_NM={nm}",
                    "-DCMAKE_OBJCOPY={objcopy}",
                    "-DCMAKE_OBJDUMP={objdump}",
                    "-DCMAKE_RANLIB={ranlib}",
                    "-DCMAKE_READELF={readelf}",
                    "-DCMAKE_STRIP={strip}",
                    # TODO(phosek): reenable once we update the host toolchain
                    # "-DCMAKE_RC_COMPILER={rc}",
                    # "-DCMAKE_MT={mt}",
                ],
            }[platform]
        )
        return options

    def toolchain_base_args(
        self, platform: str, toolchain_dir: config_types.Path
    ) -> dict[str, config_types.Path]:
        return {
            "win": {
                "cc": toolchain_dir.joinpath("bin", "clang-cl.exe"),
                "cxx": toolchain_dir.joinpath("bin", "clang-cl.exe"),
                "ar": toolchain_dir.joinpath("bin", "llvm-lib.exe"),
                "ld": toolchain_dir.joinpath("bin", "lld-link.exe"),
                "mt": toolchain_dir.joinpath("bin", "llvm-mt.exe"),
                "nm": toolchain_dir.joinpath("bin", "llvm-nm.exe"),
                "objcopy": toolchain_dir.joinpath("bin", "llvm-objcopy.exe"),
                "objdump": toolchain_dir.joinpath("bin", "llvm-objdump.exe"),
                "ranlib": toolchain_dir.joinpath("bin", "llvm-ranlib.exe"),
                "rc": toolchain_dir.joinpath("bin", "llvm-rc.exe"),
                "readelf": toolchain_dir.joinpath("bin", "llvm-readelf.exe"),
                "strip": toolchain_dir.joinpath("bin", "llvm-strip.exe"),
                "config": toolchain_dir.joinpath("bin", "llvm-config.exe"),
            },
            "mac": {
                "cc": toolchain_dir.joinpath("bin", "clang"),
                "cxx": toolchain_dir.joinpath("bin", "clang++"),
                "ar": toolchain_dir.joinpath("bin", "llvm-ar"),
                "ld": toolchain_dir.joinpath("bin", "ld64.lld"),
                "libtool": toolchain_dir.joinpath("bin", "llvm-libtool-darwin"),
                "lipo": toolchain_dir.joinpath("bin", "llvm-lipo"),
                "nm": toolchain_dir.joinpath("bin", "llvm-nm"),
                "objcopy": toolchain_dir.joinpath("bin", "llvm-objcopy"),
                "objdump": toolchain_dir.joinpath("bin", "llvm-objdump"),
                "ranlib": toolchain_dir.joinpath("bin", "llvm-ranlib"),
                "readelf": toolchain_dir.joinpath("bin", "llvm-readelf"),
                "strip": toolchain_dir.joinpath("bin", "llvm-strip"),
                "config": toolchain_dir.joinpath("bin", "llvm-config"),
            },
            "linux": {
                "cc": toolchain_dir.joinpath("bin", "clang"),
                "cxx": toolchain_dir.joinpath("bin", "clang++"),
                "ar": toolchain_dir.joinpath("bin", "llvm-ar"),
                "ld": toolchain_dir.joinpath("bin", "ld.lld"),
                "nm": toolchain_dir.joinpath("bin", "llvm-nm"),
                "objcopy": toolchain_dir.joinpath("bin", "llvm-objcopy"),
                "objdump": toolchain_dir.joinpath("bin", "llvm-objdump"),
                "ranlib": toolchain_dir.joinpath("bin", "llvm-ranlib"),
                "readelf": toolchain_dir.joinpath("bin", "llvm-readelf"),
                "strip": toolchain_dir.joinpath("bin", "llvm-strip"),
                "config": toolchain_dir.joinpath("bin", "llvm-config"),
            },
        }[platform]

    # TODO(fxbug.dev/476039801): Delete this once we confirm
    # get_pyyaml_python3 addresses all the pyyaml issues we encountered.
    def get_pyyaml_vpython(self) -> tuple[str, config_types.Path]:
        result = self.m.python3(
            "which vpython3",
            [self.resource("which.py"), "vpython3"],
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.raw_io.test_api
            ).stream_output_text("/path/to/vpython3"),
            stdout=self.m.raw_io.output_text(add_output_log=True),
        )
        vpython_path = result.stdout.strip()
        return vpython_path, self.resource("pyyaml.vpython")

    @cached_property
    def python3_path(self) -> config_types.Path:
        with self.m.step.nest("Setup Python3"):
            cipd_dir = self.m.path.start_dir / "python3_yaml"
            pkgs = self.m.cipd.EnsureFile()
            pkgs.add_package(
                "infra/3pp/tools/cpython3/${platform}",
                "version:2@3.11.6.chromium.30",
                "python3",
            )
            pkgs.add_package(
                "infra/python/wheels/pyyaml/${platform}_cp311_cp311",
                "version:5.4.1.chromium.2",
                "pyyaml",
            )
            pkgs.add_package(
                "infra/python/wheels/psutil/${platform}_cp311_cp311",
                "version:7.2.1",
                "psutil",
            )
            self.m.cipd.ensure(cipd_dir, pkgs)
            exe_name = "python3"
            if self.m.platform.is_win:
                exe_name += ".exe"
            exe_path = cipd_dir / "python3" / "bin" / exe_name
            self.m.step(
                "Install PyYaml to Python3",
                [
                    exe_path,
                    "-m",
                    "pip",
                    "install",
                    cipd_dir / "pyyaml" / "PyYAML-5.4.1-py2.py3-none-any.whl",
                ],
            )
            self.m.step(
                "Install psutil to Python3",
                [
                    exe_path,
                    "-m",
                    "pip",
                    "install",
                    cipd_dir / "psutil" / "psutil-7.2.1-py3-none-any.whl",
                ],
            )
            return exe_path

    def with_prefix(self, prefix: str) -> PrefixToolchain:
        return PrefixToolchain(self, prefix)


class PrefixToolchain:
    def __init__(self, toolchain_api: ToolchainApi, prefix: str) -> None:
        self._api = toolchain_api
        self._prefix = prefix

    def zlib_deps_flags(
        self, deps_dir: config_types.Path, is_win: bool = False
    ) -> list[str]:
        underlying = self._api
        return underlying.zlib_deps_flags(deps_dir, is_win, prefix=self._prefix)

    def libxml2_deps_flags(self, deps_dir: config_types.Path) -> list[str]:
        underlying = self._api
        return underlying.libxml2_deps_flags(deps_dir, prefix=self._prefix)

    def zstd_deps_flags(self, deps_dir: config_types.Path) -> list[str]:
        underlying = self._api
        return underlying.zstd_deps_flags(deps_dir, prefix=self._prefix)

    def curl_deps_flags(self, deps_dir: config_types.Path) -> list[str]:
        underlying = self._api
        return underlying.curl_deps_flags(deps_dir, prefix=self._prefix)

    def openssl_deps_flags(self, deps_dir: config_types.Path) -> list[str]:
        underlying = self._api
        return underlying.openssl_deps_flags(deps_dir, prefix=self._prefix)

    def httplib_deps_flags(self, deps_dir: config_types.Path) -> list[str]:
        underlying = self._api
        return underlying.httplib_deps_flags(deps_dir, prefix=self._prefix)

    def opencsd_deps_flags(self, deps_dir: config_types.Path) -> list[str]:
        underlying = self._api
        return underlying.opencsd_deps_flags(deps_dir, prefix=self._prefix)

    def toolchain_lit_flags(
        self,
        resultdb_filename: str,
        max_test_session_time: int | None = 1800,
        max_single_test_time: int | None = 600,
        allow_empty_runs: bool = False,
        jobs: int | None = None,
    ) -> list[str]:
        underlying = self._api
        return underlying.toolchain_lit_flags(
            resultdb_filename,
            max_test_session_time,
            max_single_test_time,
            allow_empty_runs,
            jobs=jobs,
            prefix=self._prefix,
        )

    def toolchain_assertion_flags(self, props: Any) -> list[str]:
        underlying = self._api
        return underlying.toolchain_assertion_flags(props, prefix=self._prefix)

    def toolchain_ml_inliner_flags(
        self,
        model_dir: config_types.Path,
        tensorflow_path: str | config_types.Path,
    ) -> list[str]:
        underlying = self._api
        return underlying.toolchain_ml_inliner_flags(
            model_dir, tensorflow_path, prefix=self._prefix
        )

    def toolchain_host_linker_flags(
        self,
        platform: str,
        libcxx_a_path: str | config_types.Path | None = None,
        include_syslibs: bool = False,
    ) -> list[str]:
        underlying = self._api
        return underlying.toolchain_host_linker_flags(
            platform,
            libcxx_a_path,
            prefix=self._prefix,
            include_syslibs=include_syslibs,
        )

    def toolchain_native_compiler_flags(
        self,
        platform: str,
        cc_path: str | config_types.Path,
        cxx_path: str | config_types.Path,
        sysroot_path: str | config_types.Path | None,
        libcxx_a_path: str | config_types.Path | None = None,
        include_asm: bool = False,
    ) -> list[str]:
        underlying = self._api
        return underlying.toolchain_native_compiler_flags(
            platform,
            cc_path,
            cxx_path,
            sysroot_path,
            libcxx_a_path,
            prefix=self._prefix,
            include_asm=include_asm,
        )

    def default_target_sysroot_flags(
        self,
        linux_sysroot: str | config_types.Path,
        focal_sysroot: str | config_types.Path | None = None,
        fuchsia_sdk: str | config_types.Path | None = None,
    ) -> list[str]:
        underlying = self._api
        return underlying.default_target_sysroot_flags(
            linux_sysroot,
            focal_sysroot,
            fuchsia_sdk,
            prefix=self._prefix,
        )

    def toolchain_lto_flags(self, lto_option: str = "{lto_option}") -> list[str]:
        underlying = self._api
        return underlying.toolchain_lto_flags(lto_option, prefix=self._prefix)

    def __getattr__(self, name: str) -> Any:
        underlying = self._api
        return getattr(underlying, name)
