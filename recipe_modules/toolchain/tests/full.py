# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, fields

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.checkout import properties as checkout_properties_pb2
from PB.recipes.fuchsia.contrib.clang import InputProperties

from RECIPE_MODULES.fuchsia import toolchain as toolchain_module
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
    platform as platform_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd: cipd_module.API
    context: context_module.API
    file: file_module.API
    path: path_module.API
    step: step_module.API
    toolchain: toolchain_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    platform: platform_module.TEST_API


PROPS = InputProperties


def RunSteps(api: DEPS) -> None:
    with api.step.nest("ensure_packages"):
        with api.context(infra_steps=True):
            pkgs = api.cipd.EnsureFile()
            cipd_dir = api.path.start_dir / "cipd"
            pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
            pkgs.add_package("fuchsia/tools/breakpad/${platform}", "latest", "breakpad")

    # Where we'll build our toolchain
    staging_dir = api.path.mkdtemp("clang")
    pkg_dir = staging_dir / "clang"
    runtime_dir = pkg_dir / "lib"

    # Build toolchain here.
    api.file.ensure_directory("create package dirs", runtime_dir)

    runtimes_spec = [
        {
            "target": ["x86_64-unknown-fuchsia", "x86_64-fuchsia"],
            # Other selector keys, like "cflags", "ldflags", or "rustflags", go here.
            "runtime": [
                # The path in "dist" should be relative to runtime.json.
                # The "debug" and "breakpad" keys will be filled in automatically.
                {
                    "soname": "libclang_rt.so",
                    "dist": "clang/lib/x86_64-unknown-fuchsia/libclang_rt.so",
                }
            ],
        },
        {
            "target": ["aarch64-unknown-fuchsia", "aarch64-fuchsia"],
            "runtime": [
                {
                    "soname": "libclang_rt.so",
                    "dist": "clang/lib/aarch64-unknown-fuchsia/libclang_rt.so",
                }
            ],
        },
    ]
    api.toolchain.strip_runtimes(
        "generate runtime.json",
        spec=runtimes_spec,
        path=pkg_dir / "lib",
        build_id_subpath="debug/.build-id",
        readelf=cipd_dir.joinpath("bin", "llvm-readelf"),
        objcopy=cipd_dir.joinpath("bin", "llvm-objcopy"),
        dump_syms=cipd_dir.joinpath("breakpad", "dump_syms", "dump_syms"),
        dist="dist",
    )

    api.toolchain.generate_license(
        llvm_dir=staging_dir / "llvm",
        pkg_dir=pkg_dir,
        projects=["llvm", "clang"],
        libxml2_src_dir=staging_dir / "libxml2",
        zlib_src_dir=staging_dir / "zlib",
        boringssl_src_dir=staging_dir / "boringssl",
        curl_src_dir=staging_dir / "curl",
        is_lldb=False,
    )

    api.toolchain.generate_license(
        llvm_dir=staging_dir / "llvm",
        pkg_dir=pkg_dir,
        projects=["llvm", "clang"],
        libxml2_src_dir=staging_dir / "libxml2",
        zlib_src_dir=staging_dir / "zlib" / "src",
        boringssl_src_dir=staging_dir / "boringssl",
        curl_src_dir=staging_dir / "curl",
        ncurses_src_dir=staging_dir / "ncurses",
        libedit_src_dir=staging_dir / "libedit",
        libffi_src_dir=staging_dir / "libffi",
        cpython_src_dir=staging_dir / "cpython",
        is_lldb=True,
    )

    api.toolchain.trigger_toolchain_build(
        "lldb",
        gitiles_repository="https://fuchsia.googlesource.com/third_party/llvm-project",
        gitiles_revision="65577e6e78b89123aeea2699fa67ac5a09318207",
        properties={
            "cas_digest": "527ffd078a64dfa3f93909ba9f8dd8d71617897a/123",
        },
        builders=["lldb-linux-x64"],
    )
    api.toolchain.trigger_toolchain_build(
        "lldb",
        gitiles_repository="https://fuchsia.googlesource.com/third_party/llvm-project",
        gitiles_revision="65577e6e78b89123aeea2699fa67ac5a09318207",
        properties={
            "cas_digest": "527ffd078a64dfa3f93909ba9f8dd8d71617897a/123",
        },
        builders=["lldb-linux-x64"],
        use_trigger=True,
    )

    assert [f.name for f in fields(api.toolchain.CheckoutOverrides)] == [
        f.name
        for f in checkout_properties_pb2.InputProperties.DESCRIPTOR.fields
        if f.message_type
        == checkout_properties_pb2.InputProperties.CustomCheckout.DESCRIPTOR
    ]
    assert api.toolchain.CheckoutOverrides().items() == []
    api.toolchain.trigger_build(
        gitiles_repository="https://fuchsia.googlesource.com/third_party/llvm-project",
        gitiles_revision="65577e6e78b89123aeea2699fa67ac5a09318207",
        checkout_overrides=api.toolchain.CheckoutOverrides(
            clang_toolchain=api.toolchain.CheckoutOverride(
                cas_digest="527ffd078a64dfa3f93909ba9f8dd8d71617897a/123",
                git_repository="https://fuchsia.googlesource.com/third_party/llvm-project",
                git_revision="65577e6e78b89123aeea2699fa67ac5a09318207",
            ),
            rust_toolchain=api.toolchain.CheckoutOverride(
                cas_digest="e3b0c44298fc1c149afbf4c8996fb92427ae41e4/0",
            ),
            gcc_toolchain=api.toolchain.CheckoutOverride(
                cas_digest="d3b07384d113edec49eaa6238ad5ff00/0",
                cas_instance="projects/other/instances/default_instance",
            ),
        ),
        builders=["fuchsia/clang_toolchain-arm64", "other_project/clang_toolchain-x64"],
    )

    api.toolchain.compiler_wrapper_flags()
    api.toolchain.toolchain_repo_flags()
    api.toolchain.toolchain_lto_flags()
    api.toolchain.toolchain_base_flags("linux")
    api.toolchain.toolchain_base_args(
        "linux", api.path.start_dir.joinpath("toolchain", "bin")
    )
    api.toolchain.toolchain_base_flags("win")
    api.toolchain.toolchain_base_args(
        "win", api.path.start_dir.joinpath("toolchain", "bin")
    )
    api.toolchain.toolchain_base_flags("mac")
    api.toolchain.toolchain_base_args(
        "mac", api.path.start_dir.joinpath("toolchain", "bin")
    )
    api.toolchain.zlib_deps_flags(api.path.start_dir)
    api.toolchain.zlib_deps_flags(api.path.start_dir, True)
    api.toolchain.libxml2_deps_flags(api.path.start_dir)
    api.toolchain.zstd_deps_flags(api.path.start_dir)
    api.toolchain.curl_deps_flags(api.path.start_dir)
    api.toolchain.openssl_deps_flags(api.path.start_dir)
    api.toolchain.httplib_deps_flags(api.path.start_dir)
    api.toolchain.zlib_deps_flags(api.path.start_dir, prefix="BOOTSTRAP_")
    api.toolchain.toolchain_lit_flags("resultdb_filename")
    api.toolchain.toolchain_lit_flags(
        "resultdb_filename",
        max_single_test_time=None,
        allow_empty_runs=True,
        jobs=32,
        prefix="BOOTSTRAP_",
    )
    api.toolchain.toolchain_assertion_flags(
        PROPS(enable_assertions=True, enable_backtraces=False),
    )
    api.toolchain.toolchain_assertion_flags(
        PROPS(enable_assertions=False, enable_backtraces=True),
        prefix="STAGE2_",
    )
    api.toolchain.toolchain_ml_inliner_flags(
        api.path.start_dir.joinpath("model"), api.path.start_dir / "tf"
    )
    api.toolchain.opencsd_deps_flags(api.path.start_dir)
    # Test PrefixToolchain delegation
    wrapper = api.toolchain.with_prefix("{BOOTSTRAP_}")
    wrapper.zlib_deps_flags(api.path.start_dir)
    wrapper.libxml2_deps_flags(api.path.start_dir)
    wrapper.zstd_deps_flags(api.path.start_dir)
    wrapper.curl_deps_flags(api.path.start_dir)
    wrapper.openssl_deps_flags(api.path.start_dir)
    wrapper.httplib_deps_flags(api.path.start_dir)
    wrapper.opencsd_deps_flags(api.path.start_dir)
    wrapper.toolchain_lit_flags("resultdb_filename", allow_empty_runs=True, jobs=32)
    wrapper.toolchain_assertion_flags(PROPS(enable_assertions=True))
    wrapper.toolchain_ml_inliner_flags(
        api.path.start_dir.joinpath("model"), api.path.start_dir / "tf"
    )
    api.toolchain.read_clang_version_from_build(api.path.start_dir, False)
    api.toolchain.get_pyyaml_vpython()
    api.step.empty(f"Python3 Path {api.toolchain.python3_path}")

    # Host linker tests
    _ = api.toolchain.toolchain_host_linker_flags("linux", include_syslibs=True)
    _ = api.toolchain.toolchain_host_linker_flags(
        "mac", api.path.start_dir / "libc++.a"
    )
    _ = wrapper.toolchain_host_linker_flags("mac", api.path.start_dir / "libc++.a")

    # Native cross-compile tests
    _ = api.toolchain.toolchain_native_compiler_flags("linux", "cc", "cxx", "sysroot")
    _ = api.toolchain.toolchain_native_compiler_flags(
        "mac", "cc", "cxx", "sysroot", api.path.start_dir / "libc++.a"
    )
    _ = wrapper.toolchain_native_compiler_flags(
        "mac", "cc", "cxx", "sysroot", api.path.start_dir / "libc++.a"
    )

    _ = api.toolchain.toolchain_native_compiler_flags(
        "linux", "cc", "cxx", "sysroot", include_asm=True
    )
    _ = wrapper.toolchain_native_compiler_flags(
        "mac",
        "cc",
        "cxx",
        "sysroot",
        api.path.start_dir / "libc++.a",
        include_asm=True,
    )

    # Target sysroots tests
    _ = api.toolchain.default_target_sysroot_flags(
        api.path.start_dir, api.path.start_dir / "focal", api.path.start_dir / "sdk"
    )
    _ = wrapper.default_target_sysroot_flags(
        api.path.start_dir, api.path.start_dir / "focal", api.path.start_dir / "sdk"
    )

    # LTO tests
    _ = api.toolchain.toolchain_lto_flags("Thin")
    _ = wrapper.toolchain_lto_flags("Full")

    # Test fallback delegation (via __getattr__) at the end to avoid step reordering
    _ = wrapper.python3_path


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("full") + api.buildbucket.ci_build()
    yield api.test("win") + api.platform.name("win") + api.buildbucket.ci_build()
