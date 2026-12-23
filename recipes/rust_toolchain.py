# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for building Rust toolchain."""

from __future__ import annotations

import datetime
import json
from collections import namedtuple
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from google.protobuf import json_format

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.recipes.fuchsia.rust_toolchain import BuildType, InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    cmake as cmake_module,
    git as git_module,
    git_checkout as git_checkout_module,
    gitiles as gitiles_module,
    macos_sdk as macos_sdk_module,
    platform_util as platform_util_module,
    python3 as python3_module,
    raw_result as raw_result_module,
    toml as toml_module,
    toolchain as toolchain_module,
    toolchain_3p_libs as toolchain_3p_libs_module,
    windows_sdk as windows_sdk_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    json as json_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
    time as time_module,
    url as url_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    cas_util: cas_util_module.API
    cipd: cipd_module.API
    cipd_util: cipd_util_module.API
    cmake: cmake_module.API
    context: context_module.API
    file: file_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    gitiles: gitiles_module.API
    json: json_module.API
    macos_sdk: macos_sdk_module.API
    path: path_module.API
    platform: platform_module.API
    platform_util: platform_util_module.API
    python3: python3_module.API
    raw_io: raw_io_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    time: time_module.API
    toml: toml_module.API
    toolchain: toolchain_module.API
    toolchain_3p_libs: toolchain_3p_libs_module.API
    url: url_module.API
    windows_sdk: windows_sdk_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    cipd: cipd_module.TEST_API
    file: file_module.TEST_API
    json: json_module.TEST_API
    path: path_module.TEST_API
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


PROPERTIES = InputProperties

PackageInfo = namedtuple(
    "PackageInfo",
    [
        "rust_version",
        "rust_revision",
        "rust_repository",
        "rust_ref",
        "llvm_revision",
        "llvm_repository",
        "llvm_version",
        "rust_stage0_toolchain",
        "rust_stage0_toolchain_instance_host",
        "rust_stage0_toolchain_instance_target",
        "rust_stage0_toolchain_revision",
        "cipd_ref_override",
    ],
)

PGODirs = namedtuple(
    "PGODirs",
    [
        "build_dir",
        "cipd_dir",
        "rust_dir",
        "pkg_dir",
        "sdk_dir",
    ],
)

PGOBuild = namedtuple(
    "PGOBuild",
    [
        "config_file",
        "host_platform",
        "product",
        "pretend",
        "revision",
        "env",
        "targets",
    ],
)

ProfileArgs = namedtuple(
    "ProfileArgs",
    [
        "pkg_dir",
        "target",
        "profile_env",
        "opt_name",
        "is_embedded",
    ],
)

TargetInfo = namedtuple(
    "TargetInfo",
    [
        "linker",
        "is_embedded",
        "sysroot",
        "lib",
    ],
)

DEFAULT_LLVM_REPO = "https://llvm.googlesource.com/llvm-project"

RUST_INSTEADOF_MAP = {
    "https://github.com/rust-lang": "https://rust.googlesource.com/rust-lang",
    "https://github.com/rust-embedded/book.git": "https://rust.googlesource.com/rust-embedded/book",
    "https://github.com/EnzymeAD/Enzyme.git": "https://rust.googlesource.com/EnzymeAD/Enzyme",
}

RUST_EXCLUDED_SUBMODULES = [
    # It is complicated to get the rustc-perf satisfy
    # licensing requirement for GoB mirroring. Exclude it for now.
    "src/tools/rustc-perf",
    # FIXME(b/575893186): Exclude tpde for now until it is mirrored into GoB.
    "src/tpde",
    # TODO(haowei): Fix the edition-guide ACL and add it back.
    "src/doc/edition-guide",
]

FUCHSIA_REPO = "fuchsia.googlesource.com"
FUCHSIA_PROJECT = "fuchsia"
FUCHSIA_REF = "refs/heads/main"
FUCHSIA_TEST_RUNNER_PATH = "scripts/clang/fuchsia_test_runner.py"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    insteadof_map = dict(RUST_INSTEADOF_MAP)
    if props.build_type == BuildType.Stage0:
        # Workaround for upstream Enzyme repo case sensitivity issue. Will be a No-op for branches
        # that are unaffected by this issue.
        insteadof_map["https://github.com/rust-lang/Enzyme.git"] = (
            "https://rust.googlesource.com/rust-lang/enzyme"
        )
    # Always use upstream stage0 for windows (http://fxbug.dev/121692)
    use_upstream_stage0 = props.use_upstream_stage0 or api.platform.is_win

    rust_dir, revision = api.git_checkout(
        props.remote,
        fallback_ref=props.default_ref,
        recursive=True,
        submodule_timeout=datetime.timedelta(minutes=30),
        insteadof=insteadof_map,
        excluded_submodules=RUST_EXCLUDED_SUBMODULES,
        use_submodule_cache=True,
    )
    # Fetch all refs because the "rust install" step assumes that the master
    # branch is checked out (see https://fxbug.dev/132937).
    with api.context(cwd=rust_dir):
        api.git.fetch(repository="origin", recurse_submodules=False)

    # FIXME(b/399417231): We can remove this once
    # https://github.com/rust-lang/rust/pull/137583, and our stage0 has
    # advanced passed this patch.
    with api.context(cwd=rust_dir):
        patched = False
        try:
            api.git.apply_patchfile(api.resource("filter-rustc-perf_old.patch"))
            patched = True
        except api.step.StepFailure:  # pragma: no cover
            api.git("restore patch", "checkout", ".")
        if not patched:  # pragma: no cover
            api.git.apply_patchfile(api.resource("filter-rustc-perf.patch"))

    host_platform = api.cipd_util.platform_name
    use_breakpad = host_platform == "linux-amd64"
    # TODO: remove this once all Rust builders set the llvm_revision
    # property.
    force_use_llvm_head = props.product == "rust_newllvm"
    used_vanilla_llvm = False
    stage0_rust_commit_hash = ""
    if not use_upstream_stage0:
        stage0_rust_commit_hash = get_stage0_rust_commit_hash(api, rust_dir)
    cipd_dir, ensure_results = fetch_cipd_packages(
        api,
        stage0_rust_commit_hash,
        host_platform,
        use_breakpad,
        use_upstream_stage0,
        allow_stage0_fallback=props.allow_fallback_stage0_to_integration,
        stage1_clang_revision=(
            f"git_revision:{props.llvm_revision}"
            if props.llvm_revision and props.use_prod_clang
            else None
        ),
    )

    with api.step.nest("update sdk"):
        sdk_dir = api.path.start_dir / "sdk"
        api.file.copytree("copy sdk", cipd_dir / "sdk", sdk_dir)
        api.file.chmod(
            "chmod pkg/sysroot/meta.json",
            sdk_dir.joinpath("pkg", "sysroot", "meta.json"),
            "0644",
        )

    llvm_dir = rust_dir / "src" / "llvm-project"
    with api.step.nest("update llvm"), api.context(cwd=llvm_dir):
        if force_use_llvm_head:
            llvm_repo, llvm_revision = checkout_llvm(
                api,
                llvm_dir,
                props.llvm_repository or DEFAULT_LLVM_REPO,
                "refs/heads/main",
            )
            used_vanilla_llvm = True
        else:
            llvm_repo, llvm_revision = checkout_llvm(
                api, llvm_dir, props.llvm_repository, props.llvm_revision
            )
            if llvm_repo:
                used_vanilla_llvm = True
            else:
                # LLVM properties are not explicitly defined.
                # Do no change the llvm-project under the rust repo
                # Only read the repo url and revision.
                llvm_repo = api.step(
                    "get LLVM repository",
                    ["git", "remote", "get-url", "origin"],
                    stdout=api.raw_io.output_text(name="llvm-repository"),
                ).stdout.strip()
                llvm_revision = api.step(
                    "get LLVM revision",
                    ["git", "rev-parse", "HEAD"],
                    stdout=api.raw_io.output_text(name="llvm-revision"),
                ).stdout.strip()
                # TODO(b/555801264): Patch LLVM to mitigate missing header on mac.
                try:
                    api.git.apply_patchfile(api.resource("mac_header.patch"))
                except api.step.StepFailure:  # pragma: no cover
                    # Do nothing if patching failed.
                    pass

    api.step.empty("Rust revision", step_text=revision)
    api.step.empty("LLVM revision", step_text=llvm_revision)

    pretend = props.local or not props.upload_to_cipd
    # build rust
    staging_dir = api.path.start_dir / "staging"
    build_dir = staging_dir / "build"
    api.file.ensure_directory("build", build_dir)
    pkg_dir = staging_dir / "rust"
    api.file.ensure_directory("create pkg_dir", pkg_dir)
    # TODO(pineapple): remove when https://github.com/rust-lang/rust/pull/116349 lands
    # on beta. might have to wait for it to reach stable depending on whether a
    # beta-backport is approved
    api.file.ensure_directory("create sysconf_dir", pkg_dir / "etc")

    # TODO(fxbug.dev/136400): Replace it with Fuchsia SDK module.
    (fuchsia_test_dir, fuchsia_test_runner) = fetch_fuchsia_test_runner_script(api)

    with api.macos_sdk(), api.windows_sdk():
        if api.platform.name == "linux":
            host_sysroot = cipd_dir / "linux"
        elif api.platform.name == "mac":
            # TODO(fxbug.dev/3043): Eventually use our own hermetic sysroot as for Linux.
            host_sysroot = api.macos_sdk.sysroot
        elif api.platform.is_win:
            host_sysroot = cast(config_types.Path, api.windows_sdk.sdk_dir)
        else:  # pragma: no cover
            assert False, "unsupported platform"

        # build llvm dependencies
        llvm_cflags = ""
        llvm_ldflags = ""
        rustflags = ""
        with api.step.nest("build llvm dependencies"):
            host_dep_libs = api.toolchain_3p_libs(
                toolchain_dir=cipd_dir,
                sysroot_dir=host_sysroot,
            )
            host_triple = api.platform_util.host.triple
            LD_PATH_FLAG = "-L" if not api.platform_util.host.is_win else "/LIBPATH:"
            zlib_install_dir = host_dep_libs.zlib.build(host_triple)
            llvm_cflags += f" -I{zlib_install_dir / 'include'}"
            llvm_ldflags += f" {LD_PATH_FLAG}{zlib_install_dir / 'lib'}"
            rustflags += f" -Clink-arg={LD_PATH_FLAG}{zlib_install_dir / 'lib'}"

            zstd_install_dir = host_dep_libs.zstd.build(host_triple)
            llvm_cflags += f" -I{zstd_install_dir / 'include'}"
            llvm_ldflags += f" {LD_PATH_FLAG}{zstd_install_dir / 'lib'}"
            rustflags += f" -Clink-arg={LD_PATH_FLAG}{zstd_install_dir / 'lib'}"

        # We use generate_config's default target list, which is all the targets
        # needed for a Fuchsia build on the current host platform. We don't
        # actually upload all of them, so some are just there to make sure they
        # keep building (important for toolchain dev workflows and especially
        # for Fuchsia targets). But each target std only adds about 90s-120s to
        # the build, depending on the machine, so it's not that expensive.
        config_file = "config.toml"
        stage0_dir = cipd_dir / "stage0"
        channel = (
            props.channel
            or api.file.read_text(
                "Read channel",
                rust_dir.joinpath("src", "ci", "channel"),
                test_data="beta",
            ).strip()
        )

        targets = [
            "aarch64-unknown-linux-gnu",
            "x86_64-unknown-linux-gnu",
            "thumbv6m-none-eabi",
            "thumbv7m-none-eabi",
            "thumbv7em-none-eabi",
            "thumbv7em-none-eabihf",
            # FIXME(https://fxbug.dev/325488864): Enable once the build for this target is working again.
            # "wasm32-unknown-unknown",
        ]
        if "mac" in host_platform:
            targets.append("aarch64-apple-darwin")
            targets.append("x86_64-apple-darwin")
        else:
            # TODO(https://fxbug.dev/42079174): Enable for mac hosts.
            targets.append("riscv32imc-unknown-none-elf")
            targets.append("riscv32imac-unknown-none-elf")
            targets.append("riscv32imafc-unknown-none-elf")
            targets.append("riscv64gc-unknown-linux-gnu")
        if "win" in host_platform:
            targets = ["x86_64-pc-windows-msvc"]

        override_windows_rc = True

        if revision in [
            "6b00bc3880198600130e1cf62b8f8a93494488cc",
            "29483883eed69d5fb4db01964cdf2af4d86e9cb2",
            "1159e78c4747b02ef996e55082b704c09b970588",
            "f8297e351a40c1439a467bbbb6879088047f50b3",
        ]:
            override_windows_rc = False  # pragma: no cover

        api.python3(
            "generate config.toml",
            [
                api.resource("generate_config.py"),
                "config_toml",
                "--targets",
                ",".join(targets),
                "--clang-prefix",
                cipd_dir,
                "--prefix",
                pkg_dir,
                "--host-sysroot",
                host_sysroot,
                "--channel",
                channel,
                "--zlib-path",
                zlib_install_dir,
                "--zstd-path",
                zstd_install_dir,
                "--temp-dir",
                api.path.start_dir,
                "--override-windows-rc",
                str(override_windows_rc),
            ]
            + ([] if use_upstream_stage0 else ["--stage0", stage0_dir])
            + (["--llvm-is-vanilla"] if used_vanilla_llvm else [])
            + (["--llvm-assertions"] if props.llvm_assertions else []),
            stdout=api.raw_io.output_text(
                leak_to=build_dir / config_file, add_output_log=True
            ),
        )

        env_data = api.python3(
            "generate environment",
            [
                api.resource("generate_config.py"),
                "environment",
                "--targets",
                ",".join(targets),
                "--source",
                rust_dir,
                "--clang-prefix",
                cipd_dir,
                "--sdk-dir",
                sdk_dir,
                "--revision",
                revision,
                "--linux-amd64-sysroot",
                cipd_dir / "linux",
                "--linux-arm64-sysroot",
                cipd_dir / "linux",
                "--linux-riscv64-sysroot",
                cipd_dir / "ubuntu20.04",
                "--temp-dir",
                api.path.start_dir,
                "--override-windows-rc",
                str(override_windows_rc),
            ]
            + ([] if use_upstream_stage0 else ["--stage0", stage0_dir])
            + (["--darwin-sysroot", host_sysroot] if api.platform.is_mac else [])
            + (["--win-sysroot", host_sysroot] if api.platform.is_win else []),
            stdout=api.raw_io.output_text(name="environment", add_output_log=True),
            step_test_data=lambda: cast(
                raw_io_module.TEST_API, api.raw_io.test_api
            ).stream_output_text(
                "\n".join(
                    [
                        "CARGO_TARGET_AARCH64_UNKNOWN_FUCHSIA_RUSTFLAGS=-Lnative=sdk/arch/arm64/sysroot/lib -Cpanic=abort",
                        "CARGO_TARGET_RISCV64GC_UNKNOWN_FUCHSIA_RUSTFLAGS=-Lnative=sdk/arch/riscv64/sysroot/lib -Cpanic=abort",
                        "CARGO_TARGET_X86_64_UNKNOWN_FUCHSIA_RUSTFLAGS=-Lnative=sdk/arch/x64/sysroot/lib -Cpanic=abort",
                    ]
                )
            ),
        )

        # Create symlinks for `ar` and `strip`. The LLVM buildlooks for `strip`
        # on PATH and the rustc wrappers provide no standard way to configure
        # where to look. `ar` is used by the `jemalloc-sys` crate and is found
        # via a PATH lookup.
        tool_symlink_dir = api.path.mkdtemp()
        if not api.platform.is_win:
            with api.step.nest("create tool symlinks"):
                for tool in ["ar", "strip"]:
                    api.file.symlink(
                        f"create {tool}".format(tool),
                        cipd_dir.joinpath("bin", f"llvm-{tool}".format(tool)),
                        tool_symlink_dir / tool,
                    )

        env = {
            "TEST_TOOLCHAIN_TMP_DIR": str(api.path.mkdtemp()),
            "CFLAGS": llvm_cflags,
            "CXXFLAGS": llvm_cflags,
            "LDFLAGS": llvm_ldflags,
            "RUSTFLAGS": rustflags,
            # fxbug.dev/432320440: This sets the build timestamp to Jan 1st 2025
            # to mitigate the issue that openssl, as part of rustc build, log its
            # build time in its output. This should be removed once we find a way
            # to strip the volatile information from all rustc dependencies.
            "SOURCE_DATE_EPOCH": "1735689600",
        }
        for line in env_data.stdout.splitlines():
            key, value = line.split("=", 1)
            env[key] = value

        version = api.file.read_text(
            "Read version", rust_dir.joinpath("src", "version"), test_data="1.75.0"
        ).strip()
        env_prefixes = {
            "PATH": [
                api.cmake.path / "bin",
                cipd_dir,
                cipd_dir / "bin",
                tool_symlink_dir,
            ]
        }
        with api.context(cwd=build_dir, env=env, env_prefixes=env_prefixes):
            # TODO(https://fxbug.dev/395627619): Profile on mac hosts.
            if not props.enable_pgo or "win" in host_platform or "mac" in host_platform:
                # Don't build fuchsia targets on windows.
                api.python3(
                    "rust install",
                    [
                        rust_dir / "x.py",
                        "install",
                        "--verbose",
                        "--config",
                        config_file,
                    ]
                    + (["--skip-stage0-validation"] if not use_upstream_stage0 else []),
                )
            else:
                pgo_optimize_rustc(
                    api,
                    PGODirs(
                        build_dir,
                        cipd_dir,
                        rust_dir,
                        pkg_dir,
                        sdk_dir,
                    ),
                    PGOBuild(
                        config_file,
                        host_platform,
                        props.product or "rust",
                        pretend,
                        revision,
                        env,
                        targets,
                    ),
                    use_upstream_stage0,
                )

        # We don't build the fuchsia runtime on windows
        if not api.platform.is_win:
            runtime_result = api.python3(
                "generate runtime spec",
                [
                    api.resource("generate_config.py"),
                    "runtime",
                    "--prefix",
                    pkg_dir,
                ],
                stdout=api.json.output(),
            )
            api.toolchain.strip_runtimes(
                "generate runtime.json",
                spec=runtime_result.stdout,
                path=pkg_dir / "lib",
                build_id_subpath="debug/.build-id",
                readelf=cipd_dir.joinpath("bin", "llvm-readelf"),
                objcopy=cipd_dir.joinpath("bin", "llvm-objcopy"),
                dump_syms=(
                    cipd_dir.joinpath("breakpad", "dump_syms", "dump_syms")
                    if use_breakpad
                    else None
                ),
                dist="dist",
            )

        # Rust & Clang disagree on the triple for M1 Macs, do a replacement
        # so it can find the correct llvm build directory.
        host_triple = api.toolchain.PLATFORM_TO_TRIPLE[host_platform].replace(
            "arm64-apple-darwin", "aarch64-apple-darwin"
        )
        api.file.copy(
            "distribute llvm-profdata",
            source=build_dir.joinpath(
                "fuchsia-build", host_triple, "llvm", "bin", exe("llvm-profdata", api)
            ),
            dest=pkg_dir / "bin",
        )

        # FIXME(https://fxbug.dev/517954380): Remove this once we have figured out how to manage the
        # licenses in the standard library vendored dependencies.
        api.file.rmtree(
            "remove rust library vendor",
            pkg_dir / "lib" / "rustlib" / "src" / "rust" / "library" / "vendor",
        )

        # Upload the toolchain to CAS before running the tests, so that it's
        # available for debugging even if the tests fail.
        digest = ""
        if not props.local:
            digest = api.cas_util.upload(pkg_dir, output_property="isolated")

            # Trigger the next stage now, so that it runs in parallel with the
            # tests below and consumes this toolchain from CAS.
            # TODO(etryzelaar): Once the Rust tests pass reliably in infra,
            # only trigger next-stage builders that upload to CIPD (i.e. prod)
            # after the tests pass and this toolchain is uploaded to CIPD, so
            # that they never publish packages built against a Rust toolchain
            # that isn't in CIPD.
            if props.next_stage_toolchain_builders:
                assert revision and llvm_revision, (revision, llvm_revision)
                api.toolchain.trigger_next_stage(
                    toolchain_name="rust_toolchain",
                    builders=props.next_stage_toolchain_builders,
                    bucket=props.next_stage_toolchain_builders_bucket,
                    properties={
                        "rust_revision": revision,
                        "llvm_revision": llvm_revision,
                    },
                    cas_digest=digest,
                    cas_property_prefix="rust_",
                    git_repository_info=props.remote,
                    git_revision_info=revision,
                )

        with api.context(cwd=build_dir, env=env, env_prefixes=env_prefixes):
            run_tests(
                api,
                env,
                cipd_dir,
                rust_dir,
                build_dir,
                sdk_dir,
                config_file,
                props.test_suites,
                props.run_on_target,
                host_sysroot,
                use_upstream_stage0,
                fuchsia_test_runner,
            )

    if not props.local:
        for builders in props.builders.values():
            # Do a full integration build. This will use the just-built toolchain
            # to build all of Fuchsia to check whether there are any regressions.
            api.toolchain.trigger_build(
                props.remote,
                revision,
                api.toolchain.CheckoutOverrides(
                    rust_toolchain=api.toolchain.CheckoutOverride(
                        cas_digest=digest,
                        git_repository=props.remote,
                        git_revision=revision,
                    ),
                ),
                builders=builders,
            )
    stage0_host_instance = ""
    stage0_target_instance = ""
    if "stage0" in ensure_results:
        stage0_pkgs = ensure_results["stage0"]
        for pkg in stage0_pkgs:
            if "host" in pkg.package:
                stage0_host_instance = pkg.instance_id
            if "target" in pkg.package:
                stage0_target_instance = pkg.instance_id
    llvm_version_data = api.file.read_text(
        name="Read LLVM version",
        source=llvm_dir.joinpath("cmake", "Modules", "LLVMVersion.cmake"),
    )
    llvm_version = parse_llvm_version(llvm_version_data)
    # package rust
    pkg_info = PackageInfo(
        rust_version=f"{version}-{channel}",
        rust_revision=revision,
        rust_repository=props.remote,
        rust_ref=api.buildbucket.build.input.gitiles_commit.ref,
        llvm_revision=llvm_revision,
        llvm_repository=llvm_repo,
        rust_stage0_toolchain_revision=(
            revision if props.build_type == BuildType.Stage0 else ""
        ),
        rust_stage0_toolchain=(
            stage0_rust_commit_hash if stage0_rust_commit_hash else ""
        ),
        rust_stage0_toolchain_instance_host=stage0_host_instance,
        rust_stage0_toolchain_instance_target=stage0_target_instance,
        llvm_version=llvm_version,
        cipd_ref_override=props.cipd_ref_override,
    )
    fail_if_exists = not props.ignore_existing_package
    upload_targets(
        api, pkg_dir, props.product or "rust", pkg_info, fail_if_exists, pretend
    )
    upload_host(
        api, pkg_dir, props.product or "rust", pkg_info, fail_if_exists, pretend
    )
    upload_rustc_dev(api, pkg_dir, pkg_info, fail_if_exists, pretend)


FUCHSIA_TRIPLE_TO_GN_ARCH = {
    "aarch64-unknown-fuchsia": "arm64",
    "riscv64gc-unknown-fuchsia": "riscv64",
    "x86_64-unknown-fuchsia": "x64",
}


def GetTargetInfo(api: DEPS, pgo_dirs: PGODirs) -> dict[str, TargetInfo | None]:
    with api.macos_sdk(), api.windows_sdk():
        lld = f"{pgo_dirs.cipd_dir}/bin/lld"
        linux = f"{pgo_dirs.cipd_dir}/linux"
        mac_info = (
            TargetInfo(None, False, api.macos_sdk.sysroot, None)
            if api.platform.name == "mac"
            else None
        )
        return {
            "aarch64-unknown-linux-gnu": TargetInfo(
                lld,
                False,
                linux,
                "aarch64-linux-gnu",
            ),
            "x86_64-unknown-linux-gnu": TargetInfo(
                lld, False, linux, "x86_64-linux-gnu"
            ),
            "riscv64gc-unknown-linux-gnu": TargetInfo(
                lld,
                False,
                f"{pgo_dirs.cipd_dir}/ubuntu20.04",
                "riscv64-linux-gnu",
            ),
            "thumbv6m-none-eabi": TargetInfo(lld, True, None, None),
            "thumbv7m-none-eabi": TargetInfo(lld, True, None, None),
            "thumbv7em-none-eabi": TargetInfo(lld, True, None, None),
            "thumbv7em-none-eabihf": TargetInfo(lld, True, None, None),
            "wasm32-unknown-unknown": TargetInfo(lld, True, None, None),
            "riscv32imc-unknown-none-elf": TargetInfo(lld, True, None, None),
            "riscv32imac-unknown-none-elf": TargetInfo(lld, True, None, None),
            "riscv32imafc-unknown-none-elf": TargetInfo(lld, True, None, None),
            "aarch64-apple-darwin": mac_info,
            "x86_64-apple-darwin": mac_info,
            "x86_64-pc-windows-msvc": (
                TargetInfo(None, False, api.windows_sdk.sdk_dir, None)
                if api.platform.is_win
                else None
            ),
        }


def pgo_optimize_rustc(
    api: DEPS,
    pgo_dirs: PGODirs,
    pgo_build: PGOBuild,
    use_upstream_stage0: bool,
) -> None:
    # Change this to 1 when debugging for faster results. Should be 2.
    stage = "2"
    # If the host arch doesn't support profile setup, just fallback to the original
    # `x.py install`
    rust_pgo_dir = api.path.mkdtemp()
    api.python3(
        "Rust PGO instrumented build",
        [
            pgo_dirs.rust_dir / "x.py",
            "install",
            "--verbose",
            "--config",
            pgo_build.config_file,
            "--rust-profile-generate",
            rust_pgo_dir,
            "--stage",
            stage,
        ]
        + (["--skip-stage0-validation"] if not use_upstream_stage0 else []),
    )

    merged_pgo_dir = api.path.mkdtemp()
    merged_pgo_profile = (
        merged_pgo_dir / f"rustc-pgo-{pgo_build.host_platform}.profdata"
    )

    profile_env = pgo_build.env.copy()
    profile_env["LLVM_PROFILE_FILE"] = rust_pgo_dir / "default_%%m_%%p.profraw"
    rustflags = profile_env["RUSTFLAGS"]

    with api.step.nest("Rust PGO Corpus"):
        target_info_map = GetTargetInfo(api, pgo_dirs)
        for opt_name in ["release", "debug"]:
            # Non-fuchsia targets
            for target in pgo_build.targets:
                target_info = target_info_map[target]
                assert target_info is not None
                linker = target_info.linker
                sysroot = target_info.sysroot
                sysroot_target = target_info.lib
                # Reuse rustflags from supplied env for sysroot.
                profile_env["RUSTFLAGS"] = " ".join(
                    [
                        rustflags,
                        f"-Clinker={linker}",
                    ]
                )
                if sysroot is not None:
                    profile_env["RUSTFLAGS"] = " ".join(
                        [
                            profile_env["RUSTFLAGS"],
                            f"-Clink-arg=--sysroot={sysroot}",
                            f"-Lnative={sysroot}/usr/lib/{sysroot_target}",
                            f"-Lnative={sysroot}/lib/{sysroot_target}",
                        ]
                    )
                profile_rustc(
                    api,
                    ProfileArgs(
                        pgo_dirs.pkg_dir,
                        target,
                        profile_env,
                        opt_name,
                        target_info.is_embedded,
                    ),
                )
            # Fuchsia targets
            for target, gn_arch in list(FUCHSIA_TRIPLE_TO_GN_ARCH.items()):
                # Override rustflags
                fuchsia_link_flags = [
                    f"-Clinker={pgo_dirs.cipd_dir}/bin/lld",
                    f"-Clink-arg=--sysroot={pgo_dirs.sdk_dir}/arch/{gn_arch}/sysroot",
                    f"-Lnative={pgo_dirs.sdk_dir}/arch/{gn_arch}/sysroot/lib",
                    f"-Lnative={pgo_dirs.sdk_dir}/arch/{gn_arch}/lib",
                    "-Cpanic=abort",
                ]
                # Ensure we pass the right ABI flags to `rustc` for SCS.
                if gn_arch == "riscv64" or gn_arch == "arm64":
                    fuchsia_link_flags.append("-Zsanitizer=shadow-call-stack")
                if gn_arch == "arm64":
                    fuchsia_link_flags.append("-Zfixed-x18")
                profile_env["RUSTFLAGS"] = " ".join(fuchsia_link_flags)

                profile_rustc(
                    api,
                    ProfileArgs(
                        pgo_dirs.pkg_dir,
                        target,
                        profile_env,
                        opt_name,
                        False,
                    ),
                )
    profdata_bin = pgo_dirs.build_dir.joinpath(
        "fuchsia-build", "host", "llvm", "bin", "llvm-profdata"
    )
    api.step(
        "Merge rust prof data",
        [
            profdata_bin,
            "merge",
            "-o",
            merged_pgo_profile,
            rust_pgo_dir,
        ],
    )

    if not pgo_build.pretend:
        # Upload profiles to cipd
        pkg_name = f"fuchsia/third_party/{pgo_build.product}/host/{pgo_build.host_platform}/profile/pgo"
        api.cipd_util.upload_package(
            pkg_name,
            merged_pgo_dir,
            search_tag={"git_revision": pgo_build.revision},
            step_name="Upload merged profile metadata",
        )

    api.python3(
        "Rust optimized install",
        [
            pgo_dirs.rust_dir / "x.py",
            "install",
            "--verbose",
            "--config",
            pgo_build.config_file,
            "--rust-profile-use",
            merged_pgo_profile,
        ]
        + (["--skip-stage0-validation"] if not use_upstream_stage0 else []),
    )


def profile_rustc(api: DEPS, profile_args: ProfileArgs) -> None:
    cargo_bin = profile_args.pkg_dir.joinpath("bin", "cargo")
    env_prefixes = {"PATH": [profile_args.pkg_dir.joinpath("bin")]}

    app = (
        "rust_embedded_hello_world" if profile_args.is_embedded else "rust_hello_world"
    )

    # TODO(https://fxbug.dev/395627619): Improve corpus beyond hello world.
    with api.context(
        cwd=api.resource(app),
        env=profile_args.profile_env,
        env_prefixes=env_prefixes,
    ):
        # TODO(https://fxbug.dev/395627619): Improve coverage by looping and compiling
        # with several sanitizers and opt levels
        command = [
            cargo_bin,
            "build",
            "--target",
            profile_args.target,
        ]
        if profile_args.opt_name == "release":
            command.append("--release")
        api.step(
            f"Profiling rustc hello world for {profile_args.target} {profile_args.opt_name}",
            command,
        )


def fetch_fuchsia_test_runner_script(
    api: DEPS,
) -> tuple[config_types.Path, config_types.Path]:
    fuchsia_test_dir = api.path.start_dir / "fuchsia_test"
    api.file.ensure_directory("create fuchsia test directory", fuchsia_test_dir)

    fuchsia_test_runner = fuchsia_test_dir / "fuchsia_test_runner.py"
    script_data = api.gitiles.fetch(
        host=FUCHSIA_REPO,
        project=FUCHSIA_PROJECT,
        path=FUCHSIA_TEST_RUNNER_PATH,
        ref=FUCHSIA_REF,
        step_name="fetch fuchsia test runner script",
        test_data=b"",
    )
    api.file.write_raw(
        "write fuchsia test runner script", fuchsia_test_runner, script_data
    )
    return (fuchsia_test_dir, fuchsia_test_runner)


def fetch_cipd_packages(
    api: DEPS,
    stage0_rust_commit_hash: str,
    host_platform: str,
    use_breakpad: bool,
    use_upstream_stage0: bool,
    allow_stage0_fallback: bool = False,
    stage1_clang_revision: str | None = None,
) -> tuple[config_types.Path, dict[str, list[cipd_module.API.Pin]]]:
    with api.step.nest("ensure_packages"):
        with api.context(infra_steps=True):
            pkgs = api.cipd.EnsureFile()
            if stage1_clang_revision:
                pkgs.add_package(
                    "fuchsia/third_party/clang/${platform}", stage1_clang_revision
                )
            else:
                pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
            pkgs.add_package("fuchsia/third_party/ninja/${platform}", "integration")

            if not api.platform.is_win:
                pkgs.add_package("fuchsia/third_party/make/${platform}", "version:4.3")

            def add_legacy_sysroot(pkgs: cipd_module.API.EnsureFile) -> None:
                # with upstream's stage0, you need to use this old sysroot version
                # because it contains libgcc_s (https://fxbug.dev/108193)
                legacy_sysroot_tag = (
                    "git_revision:db18eec0b4f14b6b16174aa2b91e016663157376"
                )
                pkgs.add_package(
                    "fuchsia/third_party/sysroot/linux", legacy_sysroot_tag, "linux"
                )

            if use_upstream_stage0:  # pragma: no cover
                add_legacy_sysroot(pkgs)
            else:
                pkgs.add_package(
                    "fuchsia/third_party/sysroot/linux", "integration", "linux"
                )
                host_triple = api.toolchain.PLATFORM_TO_TRIPLE[host_platform].replace(
                    "arm64-apple-darwin", "aarch64-apple-darwin"
                )
                if not search_and_wait_for_stage0(
                    api,
                    pkgs,
                    host_platform,
                    host_triple,
                    stage0_rust_commit_hash,
                    10 if not allow_stage0_fallback else 1,
                ):
                    if allow_stage0_fallback:
                        instance = api.cipd.describe(
                            f"fuchsia/third_party/rust/host/{host_platform}",
                            "integration",
                            test_data_tags=[
                                "git_revisions:" + "a" * 40 + "," + "b" * 40
                            ],
                        )
                        integration_tag = "integration"
                        for entry in instance.tags:
                            if entry.tag.startswith("git_revisions:"):
                                integration_tag = entry.tag
                                break
                        pkgs.add_package(
                            f"fuchsia/third_party/rust/host/{host_platform}",
                            integration_tag,
                            "stage0",
                        )
                        pkgs.add_package(
                            f"fuchsia/third_party/rust/target/{host_triple}",
                            integration_tag,
                            "stage0",
                        )
                    else:
                        raise api.step.StepFailure("No stage0 package found")

            pkgs.add_package(
                "fuchsia/third_party/sysroot/focal", "latest", "ubuntu20.04"
            )

            # Use Linux x64 SDK on all platforms. We only need the sysroot, we
            # don't use any tools so the host architecture is irrelevant.
            pkgs.add_package("fuchsia/sdk/core/linux-amd64", "latest", "sdk")
            if use_breakpad:
                pkgs.add_package(
                    "fuchsia/tools/breakpad/${platform}", "integration", "breakpad"
                )
            cipd_dir = api.path.start_dir / "cipd"
            ensure_results = api.cipd.ensure(cipd_dir, pkgs)
            return cipd_dir, ensure_results


def search_and_wait_for_stage0(
    api: DEPS,
    pkgs: cipd_module.API.EnsureFile,
    host_platform: str,
    host_triple: str,
    stage0_rust_commit_hash: str,
    wait_iteration: int,
) -> bool:
    def search_and_add_stage0(pkgs: cipd_module.API.EnsureFile, tag_name: str) -> bool:
        results = api.cipd.search(
            package_name=f"fuchsia/third_party/rust/host/{host_platform}",
            tag=f"{tag_name}:{stage0_rust_commit_hash}",
        )
        if results:
            pkgs.add_package(
                f"fuchsia/third_party/rust/host/{host_platform}",
                f"{tag_name}:{stage0_rust_commit_hash}",
                "stage0",
            )
            pkgs.add_package(
                f"fuchsia/third_party/rust/target/{host_triple}",
                f"{tag_name}:{stage0_rust_commit_hash}",
                "stage0",
            )
            return True
        return False

    for i in range(wait_iteration):
        if search_and_add_stage0(pkgs, "git_revision"):
            return True
        if search_and_add_stage0(pkgs, "rust_stage0_toolchain_revision"):
            return True
        if i != wait_iteration - 1:
            api.time.sleep(secs=5 * 60, with_step=True)
    return False


def upload_host(
    api: DEPS,
    pkg_dir: config_types.Path,
    product: str,
    pkg_info: PackageInfo,
    fail_if_exists: bool,
    pretend: bool,
) -> None:
    """
    Depending on host triple, uploads host toolchain
    """
    host_platform = api.cipd_util.platform_name

    host_manifests = [
        "manifest-cargo",
        "manifest-clippy-preview",
        "manifest-miri-preview",
        "manifest-rust-src",
        "manifest-rustc",
        "manifest-rustfmt-preview",
    ]
    extra_files = [pkg_dir.joinpath("bin", exe("llvm-profdata", api))]
    version_name = "rust"
    step_name = f"generate host manifest file paths for {host_platform}"
    pkg_name = f"fuchsia/third_party/{product}/host/{host_platform}"

    upload_package_from_toolchain_manifests(
        api,
        host_manifests,
        pkg_dir,
        extra_files,
        pkg_info,
        step_name,
        pkg_name,
        version_name,
        fail_if_exists,
        pretend,
    )


def upload_rustc_dev(
    api: DEPS,
    pkg_dir: config_types.Path,
    pkg_info: PackageInfo,
    fail_if_exists: bool,
    pretend: bool,
) -> None:
    """
    Depending on host triple, uploads the compiler libraries.
    """
    host_platform = api.cipd_util.platform_name

    host_manifests = ["manifest-rustc-dev"]
    extra_files = []
    version_name = "rustc-dev"
    step_name = f"generate host rustc-dev manifest file paths for {host_platform}"
    pkg_name = f"fuchsia/third_party/rustc-dev/{host_platform}"

    upload_package_from_toolchain_manifests(
        api,
        host_manifests,
        pkg_dir,
        extra_files,
        pkg_info,
        step_name,
        pkg_name,
        version_name,
        fail_if_exists,
        pretend,
    )


def upload_targets(
    api: DEPS,
    pkg_dir: config_types.Path,
    product: str,
    pkg_info: PackageInfo,
    fail_if_exists: bool,
    pretend: bool,
) -> None:
    """
    Depending on host platform, uploads necessary std library files
    to build against target
    """
    host_platform = api.cipd_util.platform_name
    target_triple_groups = []
    if "linux-amd64" == host_platform:
        # Upload everything.
        entries = api.file.listdir(
            "get built targets",
            pkg_dir.joinpath("lib", "rustlib"),
            test_data=[
                "install.log",
                "manifest-rustc",
                "manifest-rust-std-aarch64-unknown-fuchsia",
                "manifest-rust-std-aarch64-unknown-linux-gnu",
                "manifest-rust-std-riscv32imc-unknown-none-elf",
                "manifest-rust-std-riscv32imac-unknown-none-elf",
                "manifest-rust-std-riscv32imafc-unknown-none-elf",
                "manifest-rust-std-riscv64gc-unknown-fuchsia",
                "manifest-rust-std-thumbv7m-none-eabi",
                "manifest-rust-std-thumbv7em-none-eabi",
                "manifest-rust-std-thumbv7em-none-eabihf",
                "manifest-rust-std-wasm32-unknown-unknown",
                "manifest-rust-std-x86_64-unknown-fuchsia",
                "manifest-rust-std-x86_64-unknown-linux-gnu",
            ],
        )
        entries = [api.path.basename(ent) for ent in entries]
        prefix = "manifest-rust-std-"

        # Skip aarch64-unknown-linux-gnu since it is uploaded by the linux-arm64 builder.
        triples = [
            ent[len(prefix) :]
            for ent in entries
            if ent.startswith(prefix)
            and ent[len(prefix) :] != "aarch64-unknown-linux-gnu"
        ]

        # Bundle Fuchsia triples into one package; separate everything else.
        target_triple_groups.append(",".join(t for t in triples if "fuchsia" in t))
        target_triple_groups.extend(t for t in triples if "fuchsia" not in t)
    else:
        target_triple_groups.extend(
            {
                "linux-arm64": [
                    "aarch64-unknown-linux-gnu",
                ],
                "mac-amd64": [
                    "x86_64-apple-darwin",
                ],
                "mac-arm64": [
                    "aarch64-apple-darwin",
                ],
                "windows-amd64": [
                    "x86_64-pc-windows-msvc",
                ],
            }[host_platform]
        )

    for target_triple_group in target_triple_groups:
        manifests = [f"manifest-rust-std-{x}" for x in target_triple_group.split(",")]
        # Fuchsia targets are bundled in one... just call triple "fuchsia"
        target_name = target_triple_group
        extra_files = []
        if "fuchsia" in target_triple_group:
            # Fuchsia targets are bundled in one... just call triple "fuchsia"
            target_name = "fuchsia"
            # Fuchsia targets need metadata and separate debuginfo for runtime libraries.
            extra_files.append(pkg_dir.joinpath("lib", "debug", ".build-id"))
            extra_files.append(pkg_dir.joinpath("lib", "runtime.json"))
            # Targets include fully-stripped binaries in lib/dist
            extra_files.append(pkg_dir.joinpath("lib", "dist"))

        version_name = f"target_{target_name}"
        step_name = f"generate target manifest file paths for {target_name}"
        pkg_name = f"fuchsia/third_party/{product}/target/{target_name}"

        upload_package_from_toolchain_manifests(
            api,
            manifests,
            pkg_dir,
            extra_files,
            pkg_info,
            step_name,
            pkg_name,
            version_name,
            fail_if_exists,
            pretend,
        )


def upload_package_from_toolchain_manifests(
    api: DEPS,
    manifests: Sequence[str],
    pkg_dir: config_types.Path,
    extra_files: Sequence[config_types.Path],
    pkg_info: PackageInfo,
    step_name: str,
    pkg_name: str,
    version_name: str,
    fail_if_exists: bool,
    pretend: bool,
) -> None:
    manifest_file_step = api.python3(
        step_name,
        [
            api.resource("generate_manifest_file_paths.py"),
            "read_manifests",
            "--manifests",
            ",".join(manifests),
            "--pkg-dir",
            pkg_dir,
        ],
        stdout=api.raw_io.output_text(name="package-manifest", add_output_log=True),
    )

    pkg_file_paths = []
    for line in manifest_file_step.stdout.splitlines():
        absolute_file_path = pkg_dir.joinpath(line.strip())
        pkg_file_paths.append(absolute_file_path)
    pkg_file_paths.extend(extra_files)

    upload_package(
        api,
        pkg_name,
        pkg_dir,
        pkg_info,
        fail_if_exists,
        pretend,
        pkg_paths=pkg_file_paths,
        version_name=version_name,
    )


def upload_package(
    api: DEPS,
    pkg_name: str,
    pkg_root: config_types.Path,
    pkg_info: PackageInfo,
    fail_if_exists: bool,
    pretend: bool,
    version_name: str | None = None,
    **kwargs: Any,
) -> None:
    cipd_refs = ()
    upstream_prefix = "refs/heads/upstream/"
    if pkg_info.rust_ref == "refs/heads/main":
        cipd_refs = ("latest",)
    elif pkg_info.rust_ref.startswith(upstream_prefix):
        upstream_branch = pkg_info.rust_ref.removeprefix(upstream_prefix)
        cipd_refs = ("latest_" + upstream_branch,)
    if pkg_info.cipd_ref_override:
        cipd_refs = (pkg_info.cipd_ref_override,)

    metadata = {
        "rust_stage0_toolchain": pkg_info.rust_stage0_toolchain,
        "rust_stage0_toolchain_instance_host": pkg_info.rust_stage0_toolchain_instance_host,
        "rust_stage0_toolchain_instance_target": pkg_info.rust_stage0_toolchain_instance_target,
    }
    metadata = [(k, v) for (k, v) in metadata.items() if v]
    search_tag = {
        "git_revisions": f"{pkg_info.rust_revision},{pkg_info.llvm_revision}",
    }
    if pkg_info.rust_stage0_toolchain_revision:
        search_tag["rust_stage0_toolchain_revision"] = (
            pkg_info.rust_stage0_toolchain_revision
        )

    nonsearch_tags = {
        "rust_revision": pkg_info.rust_revision,
        "llvm_revision": pkg_info.llvm_revision,
        "rust_version": pkg_info.rust_version,
        "llvm_version": pkg_info.llvm_version,
    }

    if not pretend:
        api.cipd_util.upload_package(
            pkg_name,
            pkg_root,
            search_tag=search_tag,
            repository=f"{pkg_info.rust_repository},{pkg_info.llvm_repository}",
            metadata=metadata,
            refs=cipd_refs,
            name=version_name,
            fail_if_exists=fail_if_exists,
            tags=nonsearch_tags,
            **kwargs,
        )


# TODO(haowei): Implement this in a module.
def get_stage0_rust_commit_hash(api: DEPS, rust_dir: config_types.Path) -> str:
    stage0_file = rust_dir.joinpath("src", "stage0")
    stage0_date = None
    stage0_version = None

    if api.path.exists(api.path.start_dir / "mock_stage0"):
        api.path.mock_add_paths(stage0_file)
    else:
        api.path.mock_remove_paths(stage0_file)

    if api.path.exists(stage0_file):
        stage0_data = api.file.read_text(
            "read stage0 version info",
            stage0_file,
            test_data="compiler_git_commit_hash=abad1dea",
        )
        stage0_props = {}
        for line in stage0_data.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, _, value = line.partition("=")
            stage0_props[key.strip()] = value.strip()

        if "compiler_git_commit_hash" in stage0_props:
            return stage0_props["compiler_git_commit_hash"]

        stage0_date = stage0_props["compiler_date"]
        stage0_version = stage0_props["compiler_version"]
    else:
        stage0_compiler = api.file.read_json(
            "read stage0 version info",
            rust_dir.joinpath("src", "stage0.json"),
            test_data={"compiler": {"date": "01-01-1970", "version": "beta"}},
        )["compiler"]
        stage0_date = stage0_compiler["date"]
        stage0_version = stage0_compiler["version"]

    api.url.get_file(
        f"https://static.rust-lang.org/dist/{stage0_date}/channel-rust-{stage0_version}.toml",
        "stage0.toml",
        "download corresponding rust manifest",
    )
    return api.toml.read_file(
        "parse commit_hash from manifest",
        "stage0.toml",
        test_data={"pkg": {"rust": {"git_commit_hash": "abad1dea"}}},
    )["pkg"]["rust"]["git_commit_hash"]


# TODO(haowei): Implement this in a module.
def parse_llvm_version(version_data: str) -> str:
    lines = version_data.splitlines()
    major = "0"
    minor = "0"
    patch = "0"
    suffix = "git"
    keywords = {
        "major": "set(LLVM_VERSION_MAJOR",
        "minor": "set(LLVM_VERSION_MINOR",
        "patch": "set(LLVM_VERSION_PATCH",
        "suffix": "set(LLVM_VERSION_SUFFIX",
    }

    def parse_value(data: str, keyword: str) -> str:
        return data[data.index(keyword) + len(keyword) : data.index(")")].strip()

    for line in lines:
        if keywords["major"] in line:
            major = parse_value(line, keywords["major"])
        elif keywords["minor"] in line:
            minor = parse_value(line, keywords["minor"])
        elif keywords["patch"] in line:
            patch = parse_value(line, keywords["patch"])
        elif keywords["suffix"] in line:
            suffix = parse_value(line, keywords["suffix"])
    return f"{major}.{minor}.{patch}{suffix}"


def run_tests(
    api: DEPS,
    env: Mapping[str, Any],
    cipd_dir: config_types.Path,
    rust_dir: config_types.Path,
    build_dir: config_types.Path,
    sdk_dir: config_types.Path,
    config_file: str,
    test_suites: Sequence[str],
    run_on_target: bool,
    host_sysroot: config_types.Path,
    use_upstream_stage0: bool,
    fuchsia_test_runner_script: config_types.Path,
) -> None:
    # Run host tests. These are just the compile-only "ui" tests for
    # fuchsia targets.

    for target, host_arch in [
        ("aarch64-unknown-fuchsia", "arm"),
        ("x86_64-unknown-fuchsia", "intel"),
    ]:
        # Running the full test suite requires an emulator, which runs too slowly unless hardware
        # acceleration is available. This requires the target arch and host arch to match.
        run_target_test_suite = run_on_target and api.platform.arch == host_arch

        if run_target_test_suite:
            # Start test environment
            api.python3(
                "start test environment",
                [
                    fuchsia_test_runner_script,
                    "start",
                    "--rust-build",
                    build_dir / "fuchsia-build",
                    "--toolchain-dir",
                    cipd_dir,
                    "--sdk",
                    sdk_dir,
                    "--target",
                    target,
                    "--verbose",
                ],
            )

        # Getting target rustc flags...
        target_env = f"CARGO_TARGET_{target.upper().replace('-', '_')}_RUSTFLAGS"
        env_target_flags = env[target_env].strip().split(" ")

        target_flags = ["-Zpanic-abort-tests"]
        for env_target_flag in env_target_flags:
            if env_target_flag.startswith("-Lnative=") or env_target_flag.startswith(
                "-L="
            ):
                # `-Lnative=` does not work for compiletest... nor does `-L=`
                l_prefix = (
                    len("-Lnative=")
                    if env_target_flag.startswith("-Lnative=")
                    else len("-L=")
                )
                target_flags += ["-L", env_target_flag[l_prefix:]]
            else:
                target_flags += [env_target_flag]

        # Getting host rustc flags...
        host_sysroot_lib_path = host_sysroot / "lib"
        host_flags = [
            "-L",
            str(host_sysroot_lib_path),
        ]

        cmd = [
            rust_dir / "x.py",
            "test",
            " ".join(test_suites),
            "--config",
            config_file,
            "--stage=2",
            f"--target={target}",
            "--verbose",
            # TODO: Remove this once all toolchains we build are above this version.
        ] + (["--skip-stage0-validation"] if not use_upstream_stage0 else [])

        extra_test_flags = []
        if run_target_test_suite:
            cmd += [
                "--run=always",
                "--jobs=1",
            ]

            extra_test_flags += [
                "--remote-test-client",
                str(fuchsia_test_runner_script),
            ]
        else:
            cmd += ["--run=never"]

        test_args = [
            arg
            for flag in host_flags
            for arg in ["--test-args", "--host-rustcflags", "--test-args", flag]
        ]
        test_args += [
            arg
            for flag in target_flags
            for arg in ["--test-args", "--target-rustcflags", "--test-args", flag]
        ]
        test_args += [arg for flag in extra_test_flags for arg in ["--test-args", flag]]

        cmd += test_args

        try:
            api.python3(f"rust test {target}", cmd)
        except api.step.StepFailure:
            # Only fail entire build if `rust_test` builders fail
            if run_target_test_suite:
                raise
        finally:
            if run_target_test_suite:
                api.python3(
                    "stop test environment",
                    [
                        fuchsia_test_runner_script,
                        "stop",
                    ],
                )


def exe(name: str, api: DEPS) -> str:
    if api.platform.is_win:
        return name + ".exe"
    return name


def checkout_llvm(
    api: DEPS,
    llvm_dir: config_types.Path,
    llvm_repo: str | None = None,
    llvm_revision: str | None = None,
) -> tuple[str | None, str | None]:
    if llvm_repo and llvm_revision:
        return checkout_llvm_impl(api, llvm_dir, llvm_repo, llvm_revision)
    # Check the gitilescommit property.
    gitiles_commit = api.buildbucket.build.input.gitiles_commit
    if gitiles_commit and "llvm-project" in gitiles_commit.project:
        return checkout_llvm_impl(
            api,
            llvm_dir,
            f"https://{gitiles_commit.host}/{gitiles_commit.project}",
            gitiles_commit.id,
        )
    return None, None


def checkout_llvm_impl(
    api: DEPS, llvm_dir: config_types.Path, llvm_repo: str, llvm_revision: str
) -> tuple[str, str]:
    with api.context(cwd=llvm_dir):
        git_remote_step = api.git(
            "remote",
            "remote",
            stdout=api.raw_io.output_text(),
            step_test_data=lambda: cast(
                raw_io_module.TEST_API, api.raw_io.test_api
            ).stream_output_text("llvm"),
        )
        if "llvm" in git_remote_step.stdout.strip():
            api.git("remove remote llvm", "remote", "remove", "llvm")
        api.git.remote_add("llvm", llvm_repo)
        api.git.fetch(repository="llvm", refspec=llvm_revision)
        api.git.raw_checkout(step_name="checkout FETCH_HEAD", ref="FETCH_HEAD")
        revision = api.git.rev_parse(
            "HEAD",
            step_test_data=lambda: cast(
                raw_io_module.TEST_API, api.raw_io.test_api
            ).stream_output_text("deadbeef"),
        )
        return llvm_repo, revision


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    recipe_arch_to_cipd_arch = {
        "intel": "amd64",
        "arm": "arm64",
    }

    read_llvm_test_data = api.step_data(
        "Read LLVM version",
        api.raw_io.output_text(
            """# The LLVM Version number information

if(NOT DEFINED LLVM_VERSION_MAJOR)
  set(LLVM_VERSION_MAJOR 19)
endif()
if(NOT DEFINED LLVM_VERSION_MINOR)
  set(LLVM_VERSION_MINOR 0)
endif()
if(NOT DEFINED LLVM_VERSION_PATCH)
  set(LLVM_VERSION_PATCH 0)
endif()
if(NOT DEFINED LLVM_VERSION_SUFFIX)
  set(LLVM_VERSION_SUFFIX git)
endif()"""
        ),
    )

    def stage0_test_data(
        os: str, arch: str, tag_name: str, instances: int, iteration: int = 0
    ) -> recipe_test_api.TestData:
        if iteration:
            return api.step_data(
                f"ensure_packages.cipd search fuchsia/third_party/rust/host/{os}-{arch} {tag_name}:abad1dea ({iteration})",
                api.cipd.example_search(
                    f"fuchsia/third_party/rust/host/{os}-{arch}", instances
                ),
            )
        return api.step_data(
            f"ensure_packages.cipd search fuchsia/third_party/rust/host/{os}-{arch} {tag_name}:abad1dea",
            api.cipd.example_search(
                f"fuchsia/third_party/rust/host/{os}-{arch}", instances
            ),
        )

    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        default_props = {
            "remote": "https://fuchsia.googlesource.com/third_party/rust",
            "default_ref": "refs/heads/main",
            "product": "rust",
            "builders": {
                "linux-amd64": ["fuchsia/linux-x64-builder"],
                "mac-amd64": ["fuchsia/mac-x64-builder"],
            },
            "upload_to_cipd": True,
            "enable_pgo": True,
            "use_upstream_stage0": True,
            "test_suites": ["tests/ui"],
        }
        return api.properties(
            json_format.ParseDict({**default_props, **kwargs}, InputProperties())
        )

    for plat in ("linux", "mac", "win"):
        for arch in ("intel", "arm") if plat == "linux" else ("intel",):
            for legacy_stage0 in ("_legacy_stage0", ""):
                for branch in ("main", "upstream/beta"):
                    test = (
                        api.buildbucket_util.test(
                            f"rust_{arch}_{plat}_{branch.split('/')[-1]}{legacy_stage0}",
                            repo="third_party/rust",
                            git_ref=f"refs/heads/{branch}",
                        )
                        + api.platform.name(plat)
                        + api.platform.arch(arch)
                        + properties(
                            use_upstream_stage0=False,
                            enable_pgo=False,
                            channel="beta" if "beta" in branch else None,
                        )
                        + api.step_data(
                            "update llvm.get LLVM repository",
                            stdout=api.raw_io.output_text(
                                "https://github.com/rust-lang/llvm-project.git"
                            ),
                        )
                        + api.step_data(
                            "update llvm.get LLVM revision",
                            stdout=api.raw_io.output_text("deadbeef"),
                        )
                        + read_llvm_test_data
                    )
                    if plat != "win":
                        test += api.step_data(
                            "generate runtime spec", stdout=api.json.output([])
                        )
                        test += stage0_test_data(
                            plat,
                            "amd64" if arch == "intel" else "arm64",
                            "git_revision",
                            0,
                        )
                        test += stage0_test_data(
                            plat,
                            "amd64" if arch == "intel" else "arm64",
                            "rust_stage0_toolchain_revision",
                            1,
                        )
                    cipd_platform = plat.replace("win", "windows")
                    test += api.step_data(
                        f"generate host manifest file paths for {cipd_platform}-{recipe_arch_to_cipd_arch[arch]}",
                        stdout=api.raw_io.output_text("relative/file/path"),
                    )
                    if not legacy_stage0:
                        test += api.path.exists(api.path.start_dir / "mock_stage0")
                    yield test
    yield (
        api.buildbucket_util.test(
            "rust_llvm-linux-x64",
            repo="third_party/rust",
            git_repo="https://llvm.googlesource.com/llvm-project",
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + properties(llvm_revision="a" * 40, use_prod_clang=True, build_type="Stage0")
        + read_llvm_test_data
    )
    yield (
        api.buildbucket_util.test(
            "rust_int-linux-x64",
            repo="third_party/rust",
            git_repo="https://llvm.googlesource.com/llvm-project",
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + properties(
            llvm_revision="a" * 40,
            use_prod_clang=True,
            cipd_ref_override="latest_integration_clang",
            build_type="Stage0",
        )
        + read_llvm_test_data
    )
    yield (
        api.buildbucket_util.test("rust_intel_linux_newllvm", repo="third_party/rust")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + properties(product="rust_newllvm")
        + api.step_data("generate runtime spec", stdout=api.json.output([]))
        + read_llvm_test_data
    )
    # "emulator test" failures will fail the whole build (see `run_on_target=True`)
    yield (
        api.buildbucket_util.test(
            "failing_emulator_tests", repo="third_party/rust", status="FAILURE"
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + properties(run_on_target=True)
        + api.step_data("rust test x86_64-unknown-fuchsia", retcode=1)
    )
    yield (
        api.buildbucket_util.test(
            "waiting_stage0_lookup",
            repo="third_party/rust",
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + properties(use_upstream_stage0=False)
        + stage0_test_data(
            "linux", "amd64" if arch == "intel" else "arm64", "git_revision", 0
        )
        + stage0_test_data(
            "linux",
            "amd64" if arch == "intel" else "arm64",
            "rust_stage0_toolchain_revision",
            0,
        )
    )

    failed_stage0_lookup_test = (
        api.buildbucket_util.test(
            "failed_stage0_lookup", repo="third_party/rust", status="FAILURE"
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + properties(use_upstream_stage0=False)
        + stage0_test_data(
            "linux", "amd64" if arch == "intel" else "arm64", "git_revision", 0
        )
        + stage0_test_data(
            "linux",
            "amd64" if arch == "intel" else "arm64",
            "rust_stage0_toolchain_revision",
            0,
        )
    )

    # Test that if `src/stage0` doesn't include compiler_git_commit_hash we will fall back to
    # looking up the manifest in the channel manifest.
    failed_stage0_lookup_test += api.path.exists(
        api.path.start_dir / "mock_stage0"
    ) + api.step_data(
        "read stage0 version info",
        api.file.read_text(
            "# comment\ncompiler_date=01-01-1970\ncompiler_version=beta\n"
        ),
    )

    for i in range(2, 11):
        failed_stage0_lookup_test += stage0_test_data(
            "linux",
            "amd64" if arch == "intel" else "arm64",
            "git_revision",
            0,
            iteration=i,
        )
        failed_stage0_lookup_test += stage0_test_data(
            "linux",
            "amd64" if arch == "intel" else "arm64",
            "rust_stage0_toolchain_revision",
            0,
            iteration=i,
        )
    yield failed_stage0_lookup_test

    fallback_stage0_test = (
        api.buildbucket_util.test(
            "fallback_stage0_test", repo="third_party/rust", status="SUCCESS"
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + properties(
            use_upstream_stage0=False, allow_fallback_stage0_to_integration=True
        )
        + stage0_test_data(
            "linux", "amd64" if arch == "intel" else "arm64", "git_revision", 0
        )
        + stage0_test_data(
            "linux",
            "amd64" if arch == "intel" else "arm64",
            "rust_stage0_toolchain_revision",
            0,
        )
    )
    yield fallback_stage0_test

    yield (
        api.buildbucket_util.test(
            "rust_llvm_assertions",
            repo="third_party/rust",
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + properties(llvm_assertions=True)
        + read_llvm_test_data
    )

    def check_next_stage_properties() -> recipe_test_api.TestData:
        def check_properties(check: Any, step_odict: Any) -> None:
            step = step_odict["schedule next stage toolchain build"]
            requests = json.loads(step.stdin)["requests"]
            check(len(requests) == 1)
            props = requests[0]["scheduleBuild"]["properties"]
            check(props["rust_revision"] == "deadbeef")
            check(props["llvm_revision"] == "deadbeef")
            check("rust_cas_digest" in props)
            check("rust_cas_instance" in props)

        return api.post_check(check_properties)

    for name, upload_to_cipd in (("ci", False), ("prod", True)):
        yield (
            api.buildbucket_util.test(
                f"next_stage_{name}",
                repo="third_party/rust",
                git_repo="https://llvm.googlesource.com/llvm-project",
            )
            + api.platform.name("linux")
            + api.platform.arch("intel")
            + properties(
                llvm_repository="https://llvm.googlesource.com/llvm-project",
                llvm_revision="a" * 40,
                upload_to_cipd=upload_to_cipd,
                next_stage_toolchain_builders=["crubit-latest-rust-latest-linux-x64"],
                next_stage_toolchain_builders_bucket=name,
            )
            + read_llvm_test_data
            + check_next_stage_properties()
            + api.post_process(post_process.DropExpectation)
        )
    yield (
        api.buildbucket_util.test(
            "next_stage_failing_tests",
            repo="third_party/rust",
            git_repo="https://llvm.googlesource.com/llvm-project",
            status="FAILURE",
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + properties(
            llvm_repository="https://llvm.googlesource.com/llvm-project",
            llvm_revision="a" * 40,
            run_on_target=True,
            next_stage_toolchain_builders=["crubit-latest-rust-latest-linux-x64"],
        )
        + api.step_data("rust test x86_64-unknown-fuchsia", retcode=1)
        # The next stage doesn't wait for the tests.
        + api.post_process(
            post_process.MustRunInOrder,
            "schedule next stage toolchain build",
            "rust test x86_64-unknown-fuchsia",
        )
        + api.post_process(post_process.DropExpectation)
    )
