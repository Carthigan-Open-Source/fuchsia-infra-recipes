# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building and packaging Lean 4."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest
from PB.recipes.fuchsia.contrib.lean import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    cmake as cmake_module,
    git_checkout as git_checkout_module,
    linux_sdk as linux_sdk_module,
    macos_sdk as macos_sdk_module,
    make as make_module,
    ninja as ninja_module,
    platform_util as platform_util_module,
    raw_result as raw_result_module,
    toolchain as toolchain_module,
    toolchain_3p_libs as toolchain_3p_libs_module,
)
from RECIPE_MODULES.fuchsia.platform_util.api import Platform
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.fuchsia.toolchain_3p_libs.api import Toolchain3PLibs
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    proto as proto_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cas_util: cas_util_module.API
    cipd: cipd_module.API
    cipd_util: cipd_util_module.API
    cmake: cmake_module.API
    context: context_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    linux_sdk: linux_sdk_module.API
    macos_sdk: macos_sdk_module.API
    make: make_module.API
    ninja: ninja_module.API
    path: path_module.API
    platform: platform_module.API
    platform_util: platform_util_module.API
    proto: proto_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    toolchain: toolchain_module.API
    toolchain_3p_libs: toolchain_3p_libs_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

FUCHSIA_GITHUB_MIRROR = "https://fuchsia.googlesource.com/third_party/github.com"

DEFAULT_GIT_URL = f"{FUCHSIA_GITHUB_MIRROR}/leanprover/lean4"
DEFAULT_GIT_REF = "refs/heads/main"

GMP_GIT_URL = "https://fuchsia.googlesource.com/third_party/gmp"
GMP_REVISION = "refs/tags/v6.3.0"
# GMP 6.3.0's top-level SUBDIRS minus `tests cxx demos tune doc`. Recheck when
# bumping GMP_REVISION, and re-add `cxx` if `--enable-cxx` is ever enabled.
GMP_SUBDIRS = "mpn mpz mpq mpf printf scanf rand"

LIBUV_GIT_URL = f"{FUCHSIA_GITHUB_MIRROR}/libuv/libuv"
LIBUV_REVISION = "refs/tags/v1.48.0"

M4_VERSION = "version:1.4.18"
PKG_CONFIG_VERSION = "version:0.29.2"
MACOS_DEPLOYMENT_TARGET = "11.0"

CIPD_SERVER_HOST = "chrome-infra-packages.appspot.com"

# Test data matching the dependency pins in Lean's top-level CMakeLists.txt.
TEST_DEP_RULES = """\
ExternalProject_Add(
  cadical
  PREFIX cadical
  GIT_REPOSITORY https://github.com/arminbiere/cadical
  GIT_TAG rel-3.0.1
  BUILD_COMMAND $(MAKE) -f ${CMAKE_SOURCE_DIR}/src/cadical.mk
)
set(LEANTAR_VERSION v0.1.20)
file(
  DOWNLOAD
    https://github.com/digama0/leangz/releases/download/${LEANTAR_VERSION}/leantar.tar.gz
)
FetchContent_Declare(
  mimalloc
  GIT_REPOSITORY https://github.com/microsoft/mimalloc
  GIT_BRANCH dev3
  GIT_TAG v3.4.5
)
"""


@dataclass(frozen=True)
class Kernel:
    """An external Lean kernel that upstream release builds ship in bin/."""

    # Name of the ExternalProject_Add rule in Lean's src/CMakeLists.txt that
    # pins the kernel's repository and commit.
    project: str
    # Name of the binary installed in bin/.
    binary: str
    # Extra arguments to `cargo build`.
    cargo_args: tuple[str, ...]


KERNELS = (
    Kernel(
        project="nanoda",
        binary="nanoda_bin",
        cargo_args=("--bin", "nanoda_bin"),
    ),
    # --no-default-features drops con-ron's optional mimalloc allocator, so no
    # C code is compiled into the binary. The checker and its verdicts do not
    # depend on the allocator.
    Kernel(
        project="con-ron",
        binary="con-ron",
        cargo_args=("-p", "con-ron", "--bin", "con-ron", "--no-default-features"),
    ),
)

# Test data matching the kernel pins in Lean's src/CMakeLists.txt at v4.35.0.
TEST_KERNEL_RULES = """\
ExternalProject_Add(
  nanoda
  PREFIX nanoda
  EXCLUDE_FROM_ALL ON
  GIT_REPOSITORY https://github.com/ammkrn/nanoda_lib
  GIT_TAG 3a2407216ee84a75f9e1aead6803d0578be06ae7
  BUILD_COMMAND ${CARGO_BUILD_ENV} cargo build --release --locked
)
ExternalProject_Add(
  con-leche
  PREFIX con-leche
  EXCLUDE_FROM_ALL ON
  GIT_REPOSITORY https://github.com/leanprover/con-leche
  GIT_TAG 67f04630d88718e81aa4d07ab64501f68f105398
  BUILD_COMMAND lake build con-leche
)
ExternalProject_Add(
  con-ron
  PREFIX con-ron
  EXCLUDE_FROM_ALL ON
  GIT_REPOSITORY https://github.com/leanprover/con-ron
  GIT_TAG dd8d8218892c871276b1e569d3decbb368bba1b6
  GIT_SUBMODULES ""
  BUILD_COMMAND ${CARGO_BUILD_ENV} cargo build --release --locked
)
"""


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    remote = props.remote or DEFAULT_GIT_URL
    ref = props.revision or DEFAULT_GIT_REF

    host_platform = api.platform_util.host
    target_platform = (
        api.platform_util.platform(props.platform) if props.platform else host_platform
    )
    is_cross = target_platform != host_platform

    pkg_name = f"fuchsia/third_party/lean/{target_platform}"
    manifest = Manifest()

    lean_src_dir = api.path.start_dir / "src" / "lean4"
    _, revision = api.git_checkout(
        remote,
        path=lean_src_dir,
        fallback_ref=ref,
        submodules=False,
        step_name="checkout lean",
    )
    record_git_checkout(api, manifest, lean_src_dir, remote, revision)

    host_rust_triple = rust_target_triple(api, host_platform)
    target_rust_triple = rust_target_triple(api, target_platform)

    with api.step.nest("ensure packages"), api.context(infra_steps=True):
        cipd_dir = api.path.start_dir / "cipd"
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
        pkgs.add_package("fuchsia/third_party/m4/${platform}", M4_VERSION)
        pkgs.add_package(
            "fuchsia/third_party/pkg-config/${platform}", PKG_CONFIG_VERSION
        )
        pkgs.add_package("fuchsia/third_party/rust/host/${platform}", "integration")
        pkgs.add_package(
            f"fuchsia/third_party/rust/target/{host_rust_triple}", "integration"
        )
        if is_cross:
            pkgs.add_package(
                f"fuchsia/third_party/rust/target/{target_rust_triple}", "integration"
            )
        ensured = api.cipd.ensure(cipd_dir, pkgs)
        for subdir, pins in ensured.items():
            directory = manifest.directories[relpath(api, cipd_dir / subdir)]
            directory.cipd_server_host = CIPD_SERVER_HOST
            for pin in pins:
                directory.cipd_package[pin.package].instance_id = pin.instance_id

        cmake_dir = api.cmake.path
        _ = api.ninja.path
        make_dir = api.make.path

    deps_src_dir = api.path.start_dir / "deps" / "src"
    with api.step.nest("checkout dependencies"):
        pinned_deps = read_dependency_sources(api, lean_src_dir)
        kernel_sources = (
            [] if props.skip_kernels else read_kernel_sources(api, lean_src_dir)
        )
        for dep_name, dep_url, dep_rev in (
            ("gmp", GMP_GIT_URL, GMP_REVISION),
            ("libuv", LIBUV_GIT_URL, LIBUV_REVISION),
            *pinned_deps,
            *(
                (kernel.project, kernel_url, kernel_rev)
                for kernel, kernel_url, kernel_rev in kernel_sources
            ),
        ):
            dep_dir = deps_src_dir / dep_name
            _, dep_sha = api.git_checkout(
                dep_url,
                path=dep_dir,
                revision=dep_rev,
                submodules=False,
                step_name=f"checkout {dep_name}",
            )
            record_git_checkout(api, manifest, dep_dir, dep_url, dep_sha)

    install_dir = api.path.start_dir / "install"
    build_env = (
        {"MACOSX_DEPLOYMENT_TARGET": MACOS_DEPLOYMENT_TARGET}
        if host_platform.is_mac
        else {}
    )

    with api.linux_sdk(), api.macos_sdk(), api.context(env=build_env):
        sysroot = (
            api.linux_sdk.sysroot if host_platform.is_linux else api.macos_sdk.sysroot
        )
        tools = api.toolchain.toolchain_base_args(host_platform.os, cipd_dir)
        dep_libs = api.toolchain_3p_libs(
            toolchain_dir=cipd_dir,
            sysroot_dir=sysroot,
            manifest=manifest,
        )

        host_deps_build_dir = api.path.start_dir / "deps" / f"build-{host_platform}"
        host_deps_dir = api.path.start_dir / "deps" / f"install-{host_platform}"
        with api.step.nest(f"build dependencies for {host_platform}"):
            api.file.ensure_directory("create install bin dir", host_deps_dir / "bin")
            api.file.ensure_directory(
                "create install pkgconfig dir",
                host_deps_dir / "lib" / "pkgconfig",
            )
            build_gmp(
                api,
                host_platform,
                cipd_dir=cipd_dir,
                sysroot=sysroot,
                tools=tools,
                src_dir=deps_src_dir / "gmp",
                build_dir=host_deps_build_dir / "gmp",
                install_dir=host_deps_dir,
            )
            host_boringssl_dir = build_boringssl(api, host_platform, dep_libs)
            build_libuv(
                api,
                host_platform,
                sysroot=sysroot,
                tools=tools,
                src_dir=deps_src_dir / "libuv",
                build_dir=host_deps_build_dir / "libuv",
                install_dir=host_deps_dir,
            )
            if not is_cross:
                build_cadical(
                    api,
                    host_platform,
                    cipd_dir=cipd_dir,
                    sysroot=sysroot,
                    tools=tools,
                    lean_src_dir=lean_src_dir,
                    src_dir=deps_src_dir / "cadical",
                    build_dir=host_deps_build_dir / "cadical",
                    install_dir=host_deps_dir,
                )
            build_leantar(
                api,
                host_platform,
                cipd_dir=cipd_dir,
                sysroot=sysroot,
                tools=tools,
                src_dir=deps_src_dir / "leangz",
                build_dir=host_deps_build_dir / "leantar",
                install_dir=host_deps_dir,
            )

        if is_cross:
            target_deps_build_dir = (
                api.path.start_dir / "deps" / f"build-{target_platform}"
            )
            target_deps_dir = api.path.start_dir / "deps" / f"install-{target_platform}"
            with api.step.nest(f"build dependencies for {target_platform}"):
                api.file.ensure_directory(
                    "create install bin dir", target_deps_dir / "bin"
                )
                api.file.ensure_directory(
                    "create install pkgconfig dir",
                    target_deps_dir / "lib" / "pkgconfig",
                )
                build_gmp(
                    api,
                    target_platform,
                    cipd_dir=cipd_dir,
                    sysroot=sysroot,
                    tools=tools,
                    src_dir=deps_src_dir / "gmp",
                    build_dir=target_deps_build_dir / "gmp",
                    install_dir=target_deps_dir,
                )
                target_boringssl_dir = build_boringssl(api, target_platform, dep_libs)
                build_libuv(
                    api,
                    target_platform,
                    sysroot=sysroot,
                    tools=tools,
                    src_dir=deps_src_dir / "libuv",
                    build_dir=target_deps_build_dir / "libuv",
                    install_dir=target_deps_dir,
                )
                build_cadical(
                    api,
                    target_platform,
                    cipd_dir=cipd_dir,
                    sysroot=sysroot,
                    tools=tools,
                    lean_src_dir=lean_src_dir,
                    src_dir=deps_src_dir / "cadical",
                    build_dir=target_deps_build_dir / "cadical",
                    install_dir=target_deps_dir,
                )
                build_leantar(
                    api,
                    target_platform,
                    cipd_dir=cipd_dir,
                    sysroot=sysroot,
                    tools=tools,
                    src_dir=deps_src_dir / "leangz",
                    build_dir=target_deps_build_dir / "leantar",
                    install_dir=target_deps_dir,
                )
        else:
            target_deps_dir = host_deps_dir
            target_boringssl_dir = host_boringssl_dir

        lean_build_dir = api.path.start_dir / "build"
        make_bin = make_dir / "bin" / "make"
        with api.step.nest("lean"):
            mimalloc_dest = lean_build_dir / "mimalloc" / "src" / "mimalloc"
            api.file.ensure_directory(
                "create mimalloc parent dir",
                lean_build_dir / "mimalloc" / "src",
            )
            api.file.copytree(
                "populate mimalloc",
                deps_src_dir / "mimalloc",
                mimalloc_dest,
            )

            cmake_args: list[str | config_types.Path] = [
                f"-DCMAKE_MAKE_PROGRAM={make_bin}",
                f"-DCMAKE_C_COMPILER={tools['cc']}",
                f"-DCMAKE_CXX_COMPILER={tools['cxx']}",
                f"-DFETCHCONTENT_SOURCE_DIR_MIMALLOC={mimalloc_dest}",
                "-DFETCHCONTENT_FULLY_DISCONNECTED=ON",
                f"-DCADICAL={target_deps_dir / 'bin' / 'cadical'}",
                f"-DCADICAL_LIB={target_deps_dir / 'lib' / 'libcadical.a'}",
                f"-DCADICAL_INCLUDE_DIR={deps_src_dir / 'cadical' / 'src'}",
                f"-DLEANTAR={host_deps_dir / 'bin' / 'leantar'}",
                f"-DSTAGE1_LEANTAR={target_deps_dir / 'bin' / 'leantar'}",
                "-DUSE_GITHASH=ON",
                "-DSTAGE1_USE_GITHASH=ON",
            ]
            if host_platform.is_linux:
                cmake_args.append(f"-DCMAKE_SYSROOT={sysroot}")
            else:
                cmake_args.extend(
                    [
                        f"-DCMAKE_OSX_SYSROOT={sysroot}",
                        f"-DCMAKE_EXE_LINKER_FLAGS=-L{cipd_dir / 'lib'}",
                    ]
                )

            stage0_vars = [
                *common_stage_cmake_vars(
                    api,
                    cipd_dir=cipd_dir,
                    sysroot=sysroot,
                    tools=tools,
                    deps_install_dir=host_deps_dir,
                    boringssl_dir=host_boringssl_dir,
                    install_dir=install_dir,
                ),
                *stage0_cmake_vars(
                    api,
                    cipd_dir=cipd_dir,
                    sysroot=sysroot,
                    tools=tools,
                ),
            ]
            stage1_vars = [
                *common_stage_cmake_vars(
                    api,
                    cipd_dir=cipd_dir,
                    sysroot=sysroot,
                    tools=tools,
                    deps_install_dir=target_deps_dir,
                    boringssl_dir=target_boringssl_dir,
                    install_dir=install_dir,
                ),
                *stage1_cmake_vars(
                    api,
                    target_platform=target_platform,
                    cipd_dir=cipd_dir,
                    sysroot=sysroot,
                ),
            ]
            cmake_args.extend(f"-DSTAGE0_{kv}" for kv in stage0_vars)
            cmake_args.extend(f"-DSTAGE1_{kv}" for kv in stage1_vars)

            stage1_lean_lib_dir = lean_build_dir / "stage1" / "lib" / "lean"
            api.file.ensure_directory("create stage1 lean lib dir", stage1_lean_lib_dir)
            for lib_stem, src_lib_dir in (
                ("libgmp", target_deps_dir / "lib"),
                ("libuv", target_deps_dir / "lib"),
                ("libssl", target_boringssl_dir / "lib"),
                ("libcrypto", target_boringssl_dir / "lib"),
            ):
                lib_file = f"{lib_stem}.a"
                api.file.copy(
                    f"bundle {lib_stem}",
                    src_lib_dir / lib_file,
                    stage1_lean_lib_dir / lib_file,
                )
            # Bundle static libc++ on both Linux and macOS so consumers linking
            # with LEAN_CXX_STDLIB=-lc++ do not depend on a system libc++.
            libcxx_src = (
                cipd_dir / "lib" / "libc++.a"
                if target_platform.is_mac
                else cipd_dir / "lib" / target_rust_triple / "libc++.a"
            )
            api.file.copy(
                "bundle libcxx",
                libcxx_src,
                stage1_lean_lib_dir / "libc++.a",
            )

            path_prefixes = [
                cipd_dir / "bin",
                cmake_dir / "bin",
                make_dir / "bin",
            ]
            lean_env: dict[str, str] = {
                "AR": str(tools["ar"]),
                "CC": str(tools["cc"]),
                "CXX": str(tools["cxx"]),
                "LAKE_CACHE_DIR": "",
                "LEAN_AR": str(tools["ar"]),
                "MAKE": str(make_bin),
                "NM": str(tools["nm"]),
                "PKG_CONFIG": str(cipd_dir / "bin" / "pkg-config"),
                "PKG_CONFIG_PATH": (
                    f"{target_deps_dir / 'lib' / 'pkgconfig'}:"
                    f"{target_deps_dir / 'lib64' / 'pkgconfig'}"
                    if not is_cross
                    else ""
                ),
                "RANLIB": str(tools["ranlib"]),
                "STRIP": str(tools["strip"]),
            }

            with api.context(env=lean_env, env_prefixes={"PATH": path_prefixes}):
                api.cmake(
                    src_dir=lean_src_dir,
                    build_dir=lean_build_dir,
                    generator="Unix Makefiles",
                    extra_args=cmake_args,
                    step_name="configure",
                )
                api.make(
                    lean_build_dir,
                    args=[f"-j{api.platform.cpu_count}", "stage1"],
                    step_name="build stage1",
                )

                if not is_cross:
                    stage1_bin = lean_build_dir / "stage1" / "bin"
                    api.step("verify lean", [stage1_bin / "lean", "--version"])
                    api.step("verify leanc", [stage1_bin / "leanc", "--version"])
                    api.step("verify lake", [stage1_bin / "lake", "--version"])

                    if props.run_tests:
                        run_lean_tests(
                            api,
                            cipd_dir=cipd_dir,
                            sysroot=sysroot,
                            lean_build_dir=lean_build_dir,
                            ctest_args=list(props.ctest_args),
                        )

                api.make(
                    lean_build_dir / "stage1",
                    args=["install"],
                    step_name="install",
                )

            version_h = api.file.read_text(
                "read lean version",
                install_dir / "include" / "lean" / "version.h",
                test_data='#define LEAN_VERSION_STRING "4.37.0-pre"\n',
            )
            match = re.search(r'#define LEAN_VERSION_STRING "([^"]+)"', version_h)
            assert match, "LEAN_VERSION_STRING not found in version.h"
            lean_version = match.group(1)
            api.step.empty("lean version", step_text=lean_version)

        if kernel_sources:
            build_kernels(
                api,
                target_platform,
                kernels=[kernel for kernel, _, _ in kernel_sources],
                cipd_dir=cipd_dir,
                sysroot=sysroot,
                tools=tools,
                deps_src_dir=deps_src_dir,
                build_dir=api.path.start_dir / "kernels",
                install_dir=install_dir,
            )

    api.file.write_proto(
        "source manifest",
        install_dir / "source_manifest.json",
        manifest,
        api.proto.JSONPB,
    )

    api.cas_util.upload(install_dir, output_property="isolated")

    if props.upload_package:
        api.cipd_util.upload_package(
            pkg_name,
            install_dir,
            search_tag={"git_revision": revision},
            repository=remote,
            metadata=[("version", lean_version)],
        )


def read_dependency_sources(
    api: DEPS,
    lean_src_dir: config_types.Path,
) -> list[tuple[str, str, str]]:
    """Returns (name, mirror_url, revision) for dependencies pinned in CMakeLists.txt."""
    cmakelists = api.file.read_text(
        "read dependency pins",
        lean_src_dir / "CMakeLists.txt",
        test_data=TEST_DEP_RULES,
    )
    sources: list[tuple[str, str, str]] = []
    for call, name in (
        ("ExternalProject_Add", "cadical"),
        ("FetchContent_Declare", "mimalloc"),
    ):
        pin = github_pin(cmakelists, call, name)
        assert pin, f"Missing {call}({name}) GitHub pin in CMakeLists.txt"
        sources.append((name, *pin))

    leantar_ver = re.search(
        r'set\(\s*LEANTAR_VERSION\s+"?([^\s")]+)"?\s*\)', cmakelists
    )
    leantar_repo = re.search(
        r"https://github\.com/([^\s/]+/[^\s/]+)/releases/download/\$\{LEANTAR_VERSION\}",
        cmakelists,
    )
    assert leantar_ver and leantar_repo, "Missing LEANTAR_VERSION in CMakeLists.txt"
    sources.append(
        (
            "leangz",
            f"{FUCHSIA_GITHUB_MIRROR}/{leantar_repo.group(1)}",
            tag_to_revision(leantar_ver.group(1)),
        )
    )
    return sources


def read_kernel_sources(
    api: DEPS,
    lean_src_dir: config_types.Path,
) -> list[tuple[Kernel, str, str]]:
    """Returns (kernel, mirror_url, revision) for kernels pinned in src/CMakeLists.txt.

    Reading the pins from the checked-out Lean keeps the kernels in sync with
    the Lean revision being built.
    """
    cmakelists = api.file.read_text(
        "read kernel pins",
        lean_src_dir / "src" / "CMakeLists.txt",
        test_data=TEST_KERNEL_RULES,
    )
    sources: list[tuple[Kernel, str, str]] = []
    for kernel in KERNELS:
        pin = github_pin(cmakelists, "ExternalProject_Add", kernel.project)
        if not pin:
            raise api.step.StepFailure(
                f"Lean's src/CMakeLists.txt does not pin a GitHub commit for "
                f"{kernel.project}; set skip_kernels to build without kernels"
            )
        sources.append((kernel, *pin))
    return sources


def github_pin(cmakelists: str, call: str, name: str) -> tuple[str, str] | None:
    """Returns (mirror_url, revision) from a CMake call's GitHub repository and tag."""
    rule = re.search(
        rf"{call}\(\s*{re.escape(name)}\s((?:[^()]|\([^()]*\))*)\)",
        cmakelists,
    )
    rule_body = rule.group(1) if rule else ""
    repo = re.search(r"\sGIT_REPOSITORY\s+https://github\.com/(\S+)", rule_body)
    tag = re.search(r'\sGIT_TAG\s+"?([^\s"]+)"?', rule_body)
    if not (repo and tag):
        return None
    return (
        f"{FUCHSIA_GITHUB_MIRROR}/{repo.group(1).removesuffix('.git')}",
        tag_to_revision(tag.group(1)),
    )


def tag_to_revision(tag: str) -> str:
    return (
        tag
        if re.fullmatch(r"[0-9a-fA-F]{40}", tag) or tag.startswith("refs/")
        else f"refs/tags/{tag}"
    )


def build_gmp(
    api: DEPS,
    platform: Platform,
    *,
    cipd_dir: config_types.Path,
    sysroot: config_types.Path,
    tools: Mapping[str, config_types.Path],
    src_dir: config_types.Path,
    build_dir: config_types.Path,
    install_dir: config_types.Path,
) -> None:
    """Builds static PIC GMP."""
    host_platform = api.platform_util.host
    with api.step.nest("gmp"):
        api.file.ensure_directory("create build dir", build_dir)
        with api.context(
            cwd=build_dir,
            env_prefixes={"PATH": [cipd_dir / "bin", api.make.path / "bin"]},
        ):
            api.step(
                "configure",
                [
                    src_dir / "configure",
                    f"--prefix={install_dir}",
                    f"--build={host_platform.triple}",
                    f"--host={platform.triple}",
                    "--disable-shared",
                    "--enable-static",
                    "--with-pic",
                    f"M4={cipd_dir / 'bin' / 'm4'}",
                    f"CC={tools['cc']}",
                    f"CXX={tools['cxx']}",
                    f"CC_FOR_BUILD={tools['cc']} --target={host_platform.triple} --sysroot={sysroot}",
                    f"AR={tools['ar']}",
                    f"RANLIB={tools['ranlib']}",
                    f"NM={tools['nm']}",
                    f"LD={tools['ld']}",
                    f"CPPFLAGS=--target={platform.triple} --sysroot={sysroot}",
                    f"CFLAGS=-O2 -fPIC --target={platform.triple} --sysroot={sysroot}",
                    f"CXXFLAGS=-O2 -fPIC --target={platform.triple} --sysroot={sysroot}",
                    f"LDFLAGS=--target={platform.triple} --sysroot={sysroot}",
                ],
            )
            # Build and install only the library subdirs so git checkout mtimes
            # never trigger yacc/flex/makeinfo regeneration in demos/ or doc/.
            api.make(
                build_dir,
                args=[f"-j{api.platform.cpu_count}", f"SUBDIRS={GMP_SUBDIRS}"],
                step_name="build",
            )
            api.make(
                build_dir,
                args=[f"SUBDIRS={GMP_SUBDIRS}", "install"],
                step_name="install",
            )


def build_boringssl(
    api: DEPS,
    platform: Platform,
    dep_libs: Toolchain3PLibs,
) -> config_types.Path:
    """Builds static PIC BoringSSL with OpenSSL 3 version compatibility."""
    boringssl_extra_args = [
        "-DCMAKE_INSTALL_LIBDIR=lib",
        "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
        "-DBUILD_SHARED_LIBS=OFF",
    ]
    if platform != api.platform_util.host:
        boringssl_extra_args.extend(f"-D{kv}" for kv in cmake_cross_vars(platform))
    boringssl_install_dir = dep_libs.boringssl.build(
        platform.triple,
        cmake_extra_args=boringssl_extra_args,
    )
    opensslv_h = boringssl_install_dir / "include" / "openssl" / "opensslv.h"
    opensslv_content = api.file.read_text(
        "read boringssl opensslv header",
        opensslv_h,
        test_data="#include <openssl/crypto.h>\n",
    )
    api.file.write_text(
        "patch boringssl opensslv header",
        opensslv_h,
        opensslv_content
        + "\n#undef OPENSSL_VERSION_NUMBER\n#define OPENSSL_VERSION_NUMBER 0x30000000L\n",
    )
    return boringssl_install_dir


def build_libuv(
    api: DEPS,
    platform: Platform,
    *,
    sysroot: config_types.Path,
    tools: Mapping[str, config_types.Path],
    src_dir: config_types.Path,
    build_dir: config_types.Path,
    install_dir: config_types.Path,
) -> None:
    """Builds static PIC libuv and writes a portable libuv.pc."""
    with api.step.nest("libuv"):
        libuv_args: list[str | config_types.Path] = [
            f"-DCMAKE_MAKE_PROGRAM={api.ninja.path}",
            f"-DCMAKE_INSTALL_PREFIX={install_dir}",
            "-DCMAKE_INSTALL_LIBDIR=lib",
            f"-DCMAKE_C_COMPILER={tools['cc']}",
            f"-DCMAKE_AR={tools['ar']}",
            f"-DCMAKE_RANLIB={tools['ranlib']}",
            "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
            "-DLIBUV_BUILD_TESTS=OFF",
            "-DLIBUV_BUILD_BENCH=OFF",
            "-DLIBUV_BUILD_SHARED=OFF",
            f"-DCMAKE_C_FLAGS=--target={platform.triple}",
            f"-DCMAKE_SYSROOT={sysroot}"
            if platform.is_linux
            else f"-DCMAKE_OSX_SYSROOT={sysroot}",
        ]
        if platform != api.platform_util.host:
            libuv_args.extend(f"-D{kv}" for kv in cmake_cross_vars(platform))
        api.cmake.build_with_ninja(
            src_dir=src_dir,
            build_dir=build_dir,
            build_type="Release",
            extra_args=libuv_args,
        )
        libuv_pc = api.file.read_text(
            "read libuv pkgconfig",
            install_dir / "lib" / "pkgconfig" / "libuv-static.pc",
            test_data="Libs: -L${libdir} -l:libuv.a -lpthread\n",
        )
        # libuv-static.pc uses GNU ld `-l:libuv.a`, which ld64.lld on macOS
        # rejects; `-luv` resolves to our static libuv.a on both platforms.
        api.file.write_text(
            "write libuv pkgconfig",
            install_dir / "lib" / "pkgconfig" / "libuv.pc",
            libuv_pc.replace("-l:libuv.a", "-luv"),
        )


def build_cadical(
    api: DEPS,
    platform: Platform,
    *,
    cipd_dir: config_types.Path,
    sysroot: config_types.Path,
    tools: Mapping[str, config_types.Path],
    lean_src_dir: config_types.Path,
    src_dir: config_types.Path,
    build_dir: config_types.Path,
    install_dir: config_types.Path,
) -> None:
    """Builds CaDiCaL binary and static library using Lean's src/cadical.mk."""
    with api.step.nest("cadical"):
        cadical_work_dir = build_dir / "src" / "cadical"
        api.file.ensure_directory("create build dir", cadical_work_dir)
        api.file.symlink(
            "symlink cadical src",
            src_dir / "src",
            cadical_work_dir / "src",
        )
        cadical_ldflags = f"--target={platform.triple} --sysroot={sysroot}"
        if platform.is_mac:
            cadical_ldflags += f" -nostdlib++ {cipd_dir / 'lib' / 'libc++.a'}"
        api.make(
            cadical_work_dir,
            args=[
                "-f",
                lean_src_dir / "src" / "cadical.mk",
                f"-j{api.platform.cpu_count}",
                f"CXX={tools['cxx']}",
                f"CXXFLAGS=-O3 -fPIC -fvisibility=hidden -DNCLOSEFROM --target={platform.triple} --sysroot={sysroot}",
                f"LDFLAGS={cadical_ldflags}",
                f"AR={tools['ar']}",
            ],
            step_name="build",
        )
        cadical_dest = install_dir / "bin" / "cadical"
        api.file.copy(
            "install cadical binary",
            build_dir / "cadical",
            cadical_dest,
        )
        api.file.chmod("chmod cadical binary", cadical_dest, "0755")
        api.file.copy(
            "install libcadical",
            build_dir / "libcadical.a",
            install_dir / "lib" / "libcadical.a",
        )


def build_leantar(
    api: DEPS,
    platform: Platform,
    *,
    cipd_dir: config_types.Path,
    sysroot: config_types.Path,
    tools: Mapping[str, config_types.Path],
    src_dir: config_types.Path,
    build_dir: config_types.Path,
    install_dir: config_types.Path,
) -> None:
    """Builds leantar from leangz with Cargo."""
    with api.step.nest("leantar"):
        release_dir = cargo_build(
            api,
            platform,
            cipd_dir=cipd_dir,
            sysroot=sysroot,
            tools=tools,
            src_dir=src_dir,
            target_dir=build_dir,
            cargo_args=("--bin", "leantar"),
        )
        leantar_dest = install_dir / "bin" / "leantar"
        api.file.copy(
            "install leantar binary",
            release_dir / "leantar",
            leantar_dest,
        )
        api.file.chmod("chmod leantar binary", leantar_dest, "0755")


def build_kernels(
    api: DEPS,
    platform: Platform,
    *,
    kernels: list[Kernel],
    cipd_dir: config_types.Path,
    sysroot: config_types.Path,
    tools: Mapping[str, config_types.Path],
    deps_src_dir: config_types.Path,
    build_dir: config_types.Path,
    install_dir: config_types.Path,
) -> None:
    """Builds the kernels and installs them in bin/ next to leanexport.

    Anneal uses leanexport, nanoda_bin, and con-ron together, and rejects a
    toolchain that has only some of them.
    """
    with api.step.nest("kernels"):
        for kernel in kernels:
            with api.step.nest(kernel.binary):
                release_dir = cargo_build(
                    api,
                    platform,
                    cipd_dir=cipd_dir,
                    sysroot=sysroot,
                    tools=tools,
                    src_dir=deps_src_dir / kernel.project,
                    target_dir=build_dir / kernel.binary,
                    cargo_args=kernel.cargo_args,
                )
                kernel_dest = install_dir / "bin" / kernel.binary
                api.file.copy(
                    "install binary",
                    release_dir / kernel.binary,
                    kernel_dest,
                )
                api.file.chmod("chmod binary", kernel_dest, "0755")
                if platform == api.platform_util.host:
                    api.step("verify", [kernel_dest, "--help"])


def cargo_build(
    api: DEPS,
    platform: Platform,
    *,
    cipd_dir: config_types.Path,
    sysroot: config_types.Path,
    tools: Mapping[str, config_types.Path],
    src_dir: config_types.Path,
    target_dir: config_types.Path,
    cargo_args: tuple[str, ...],
) -> config_types.Path:
    """Runs `cargo build --release --locked` for platform.

    Returns the directory containing the built binaries.
    """
    host_platform = api.platform_util.host
    r_triple = rust_target_triple(api, platform)
    host_c_flags = f"--target={host_platform.triple} --sysroot={sysroot}"
    cargo_env: dict[str, str] = {
        "HOST_AR": str(tools["ar"]),
        "HOST_CC": str(tools["cc"]),
        "HOST_CFLAGS": host_c_flags,
        "HOST_CXX": str(tools["cxx"]),
        "HOST_CXXFLAGS": host_c_flags,
        "PKG_CONFIG_LIBDIR": "",
        "PKG_CONFIG_PATH": "",
        "RANLIB": str(tools["ranlib"]),
        "RUSTC": str(cipd_dir / "bin" / "rustc"),
    }
    for triple, plat in {
        rust_target_triple(api, p): p for p in (host_platform, platform)
    }.items():
        u_triple = triple.replace("-", "_")
        c_flags = f"--target={plat.triple} --sysroot={sysroot}"
        cargo_env.update(
            {
                f"AR_{u_triple}": str(tools["ar"]),
                f"CC_{u_triple}": str(tools["cc"]),
                f"CFLAGS_{u_triple}": c_flags,
                f"CXX_{u_triple}": str(tools["cxx"]),
                f"CXXFLAGS_{u_triple}": c_flags,
            }
        )
    host_rustflags = [
        f"-Clink-arg=--target={host_platform.triple}",
        f"-Clink-arg=--sysroot={sysroot}",
        "-Cdefault-linker-libraries=yes",
    ]
    target_rustflags = [
        f"-Clink-arg=--target={platform.triple}",
        f"-Clink-arg=--sysroot={sysroot}",
        "-Cdefault-linker-libraries=yes",
    ]
    # Use Cargo's host-config + target-applies-to-host so build scripts and
    # proc macros link hermetically with clang and the SDK sysroot even when
    # --target is passed (https://github.com/rust-lang/cargo/issues/4423).
    cargo_cmd: list[str | config_types.Path] = [
        cipd_dir / "bin" / "cargo",
        "-Z",
        "host-config",
        "-Z",
        "target-applies-to-host",
        "build",
        "--release",
        "--locked",
        *cargo_args,
        "--target",
        r_triple,
        "--target-dir",
        target_dir,
        "--config",
        "target-applies-to-host=false",
        "--config",
        f'host.linker="{tools["cc"]}"',
        "--config",
        f"host.rustflags={json.dumps(host_rustflags)}",
        "--config",
        f'target.{r_triple}.linker="{tools["cc"]}"',
        "--config",
        f"target.{r_triple}.rustflags={json.dumps(target_rustflags)}",
    ]
    with api.context(
        cwd=src_dir,
        env=cargo_env,
        env_prefixes={"PATH": [cipd_dir / "bin"]},
    ):
        api.step("cargo build", cargo_cmd)
    return target_dir / r_triple / "release"


def run_lean_tests(
    api: DEPS,
    *,
    cipd_dir: config_types.Path,
    sysroot: config_types.Path,
    lean_build_dir: config_types.Path,
    ctest_args: list[str],
) -> None:
    with api.step.nest("test"):
        # Clang loads <tool>.cfg next to the binary, so writing clang.cfg and
        # clang++.cfg supplies --sysroot for ctest/lake/leanc compiler calls
        # without baking builder paths into shipped leanc or shell wrappers.
        for tool_name in ("clang", "clang++"):
            api.file.write_text(
                f"write {tool_name} config",
                cipd_dir / "bin" / f"{tool_name}.cfg",
                f"--sysroot={sysroot}\n",
            )

        lean_githash = api.file.read_text(
            "read lake githash",
            lean_build_dir / "stage1" / "lake-githash",
            test_data="deadbeef",
        ).strip()
        test_env: dict[str, str] = {
            "LEAN_GITHASH": lean_githash,
        }
        if api.platform_util.host.is_mac:
            test_env["SDKROOT"] = str(sysroot)
            test_env["LIBRARY_PATH"] = str(cipd_dir / "lib")

        with api.context(env=test_env):
            # TODO: Move ctest into the api.cmake module.
            api.step(
                "ctest",
                [
                    api.cmake.path / "bin" / "ctest",
                    "--test-dir",
                    lean_build_dir / "stage1",
                    "--output-on-failure",
                    f"-j{api.platform.cpu_count}",
                    *ctest_args,
                ],
            )


def cmake_cross_vars(platform: Platform) -> list[str]:
    processor = cmake_processor(platform)
    vars_list = [
        f"CMAKE_SYSTEM_NAME={'Darwin' if platform.is_mac else 'Linux'}",
        f"CMAKE_SYSTEM_PROCESSOR={processor}",
        f"CMAKE_C_COMPILER_TARGET={platform.triple}",
        f"CMAKE_CXX_COMPILER_TARGET={platform.triple}",
        f"CMAKE_ASM_COMPILER_TARGET={platform.triple}",
    ]
    if platform.is_mac:
        vars_list.append(f"CMAKE_OSX_ARCHITECTURES={processor}")
    return vars_list


def common_stage_cmake_vars(
    api: DEPS,
    *,
    cipd_dir: config_types.Path,
    sysroot: config_types.Path,
    tools: Mapping[str, config_types.Path],
    deps_install_dir: config_types.Path,
    boringssl_dir: config_types.Path,
    install_dir: config_types.Path,
) -> list[str]:
    vars_list = [
        "CMAKE_BUILD_TYPE=Release",
        f"CMAKE_INSTALL_PREFIX={install_dir}",
        f"CMAKE_MAKE_PROGRAM={api.make.path / 'bin' / 'make'}",
        f"CMAKE_C_COMPILER={tools['cc']}",
        f"CMAKE_CXX_COMPILER={tools['cxx']}",
        f"CMAKE_AR={tools['ar']}",
        f"CMAKE_RANLIB={tools['ranlib']}",
        f"CMAKE_STRIP={tools['strip']}",
        f"CMAKE_PREFIX_PATH={deps_install_dir}",
        f"PKG_CONFIG_EXECUTABLE={cipd_dir / 'bin' / 'pkg-config'}",
        f"OPENSSL_ROOT_DIR={boringssl_dir}",
        "OPENSSL_USE_STATIC_LIBS=TRUE",
        "LEAN_CXX_STDLIB=-lc++",
        "STRIP_BINARIES=OFF",
        "CCACHE=OFF",
    ]
    if api.platform_util.host.is_linux:
        vars_list.append(f"CMAKE_SYSROOT={sysroot}")
    else:
        vars_list.extend(
            [
                f"CMAKE_OSX_SYSROOT={sysroot}",
                f"CMAKE_LIBTOOL={tools['libtool']}",
                f"CMAKE_LIPO={tools['lipo']}",
                f"CMAKE_SHARED_LINKER_FLAGS=-L{cipd_dir / 'lib'}",
                f"CMAKE_MODULE_LINKER_FLAGS=-L{cipd_dir / 'lib'}",
            ]
        )
    return vars_list


def stage0_cmake_vars(
    api: DEPS,
    *,
    cipd_dir: config_types.Path,
    sysroot: config_types.Path,
    tools: Mapping[str, config_types.Path],
) -> list[str]:
    lean_linker_flags = [f"--sysroot={sysroot}"]
    vars_list = [
        f"LEANC_CC={tools['cc']}",
        f"LEANC_EXTRA_CC_FLAGS=--sysroot={sysroot}",
    ]
    if api.platform_util.host.is_mac:
        lean_linker_flags.extend(
            [f"-L{cipd_dir / 'lib'}", "-headerpad_max_install_names"]
        )
        vars_list.append(f"CMAKE_EXE_LINKER_FLAGS=-L{cipd_dir / 'lib'}")
    vars_list.append(f"LEAN_EXTRA_LINKER_FLAGS={' '.join(lean_linker_flags)}")
    return vars_list


def stage1_cmake_vars(
    api: DEPS,
    *,
    target_platform: Platform,
    cipd_dir: config_types.Path,
    sysroot: config_types.Path,
) -> list[str]:
    stage1_cc_flags = [
        f"--target={target_platform.triple}",
        f"--sysroot={sysroot}",
    ]
    stage1_exe_linker_flags = list(stage1_cc_flags)
    if target_platform.is_mac:
        stage1_exe_linker_flags.append(f"-L{cipd_dir / 'lib'}")
        portable_linker_flags = "-lgmp -luv -lssl -lcrypto -headerpad_max_install_names"
    else:
        portable_linker_flags = "-lgmp -luv -lssl -lcrypto -lpthread -ldl -lrt"
    weak_leanc_args_toml = ", ".join(f'"{flag}"' for flag in stage1_cc_flags)
    # Pass build-time --target/--sysroot via non-embedded CMake variables
    # (LEANC_OPTS for leanc.sh, LEAN_WEAK_LEANC_ARGS_TOML for lakefile.toml,
    # CMAKE_EXE_LINKER_FLAGS for leanir/executables) so shipped leanc and
    # libleanshared contain no ephemeral builder paths.
    vars_list = [
        "LEANC_CC=clang",
        "LEAN_STANDALONE=ON",
        "LEAN_TEST_VARS=",
        "LEANC_EXTRA_CC_FLAGS=",
        "LEANC_INTERNAL_FLAGS=",
        "LEANC_INTERNAL_LINKER_FLAGS=",
        f"LEANC_OPTS={' '.join(stage1_cc_flags)}",
        f"LEAN_WEAK_LEANC_ARGS_TOML={weak_leanc_args_toml}",
        f"CMAKE_EXE_LINKER_FLAGS={' '.join(stage1_exe_linker_flags)}",
        f"LEAN_EXTRA_LINKER_FLAGS={portable_linker_flags}",
    ]
    if target_platform != api.platform_util.host:
        vars_list.extend(cmake_cross_vars(target_platform))
        vars_list.append(f"LEAN_PLATFORM_TARGET={target_platform.triple}")
    return vars_list


def rust_target_triple(api: DEPS, platform: Platform) -> str:
    return api.toolchain.PLATFORM_TO_TRIPLE[platform.platform].replace(
        "arm64-apple-darwin", "aarch64-apple-darwin"
    )


def cmake_processor(platform: Platform) -> str:
    if platform.arch == "amd64":
        return "x86_64"
    return "arm64" if platform.is_mac else "aarch64"


def record_git_checkout(
    api: DEPS,
    manifest: Manifest,
    checkout_dir: config_types.Path,
    repo_url: str,
    revision: str,
) -> None:
    git_checkout = manifest.directories[relpath(api, checkout_dir)].git_checkout
    git_checkout.repo_url = repo_url
    git_checkout.revision = revision


def relpath(api: DEPS, path: config_types.Path) -> str:
    return str(api.path.relpath(path, api.path.start_dir))


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def test(
        name: str,
        *,
        os_name: str = "linux",
        arch_name: str = "intel",
        status: str = "SUCCESS",
        **props: Any,
    ) -> recipe_test_api.TestData:
        return (
            api.buildbucket_util.test(
                name,
                git_repo=DEFAULT_GIT_URL,
                revision="a" * 40,
                status=status,
            )
            + api.platform.name(os_name)
            + api.platform.arch(arch_name)
            + api.properties(InputProperties(**props))
        )

    yield (
        test(
            "native_linux",
            upload_package=True,
            run_tests=True,
            ctest_args=["-R", "leanruntest"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "checkout dependencies.checkout cadical.git fetch",
            ["refs/tags/rel-3.0.1"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "checkout dependencies.checkout mimalloc.git fetch",
            ["refs/tags/v3.4.5"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "checkout dependencies.checkout leangz.git fetch",
            ["refs/tags/v0.1.20"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "build dependencies for linux-amd64.gmp.build",
            [f"SUBDIRS={GMP_SUBDIRS}"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "build dependencies for linux-amd64.gmp.install",
            [f"SUBDIRS={GMP_SUBDIRS}", "install"],
        )
        + api.post_check(post_process.MustRun, "lean.bundle libcxx")
        + api.post_check(
            post_process.StepCommandContains,
            "lean.configure",
            ["-DSTAGE1_LEANC_CC=clang"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "lean.configure",
            [
                "-DSTAGE1_LEANC_EXTRA_CC_FLAGS=",
                "-DSTAGE1_LEANC_INTERNAL_FLAGS=",
                "-DSTAGE1_LEANC_INTERNAL_LINKER_FLAGS=",
            ],
        )
        + api.post_check(post_process.MustRun, "lean.test.write clang config")
        + api.post_check(post_process.MustRun, "lean.test.write clang++ config")
        + api.post_check(
            post_process.StepCommandContains,
            "lean.test.ctest",
            ["-R", "leanruntest"],
        )
        + api.post_check(
            post_process.StepEnvContains,
            "lean.test.ctest",
            {
                "CC": "[START_DIR]/cipd/bin/clang",
                "CXX": "[START_DIR]/cipd/bin/clang++",
            },
        )
        + api.post_check(
            post_process.MustRun,
            "cipd.register fuchsia/third_party/lean/linux-amd64",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("native_mac", os_name="mac", arch_name="arm", run_tests=True)
        + api.post_check(post_process.MustRun, "lean.bundle libcxx")
        + api.post_check(
            post_process.StepCommandContains,
            "build dependencies for mac-arm64.libuv.write libuv pkgconfig",
            ["Libs: -L${libdir} -luv -lpthread\n"],
        )
        + api.post_check(
            post_process.StepEnvContains,
            "build dependencies for mac-arm64.gmp.configure",
            {"MACOSX_DEPLOYMENT_TARGET": MACOS_DEPLOYMENT_TARGET},
        )
        + api.post_check(
            post_process.StepEnvContains,
            "lean.configure",
            {"MACOSX_DEPLOYMENT_TARGET": MACOS_DEPLOYMENT_TARGET},
        )
        + api.post_check(
            post_process.StepCommandContains,
            "lean.configure",
            ["-DCMAKE_OSX_SYSROOT=[START_DIR]/xcode"],
        )
        + api.post_check(post_process.MustRun, "lean.test.write clang config")
        + api.post_check(
            post_process.StepEnvContains,
            "lean.test.ctest",
            {
                "SDKROOT": "[START_DIR]/xcode",
                "LIBRARY_PATH": "[START_DIR]/cipd/lib",
            },
        )
        + api.post_check(post_process.DoesNotRun, "cipd")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("cross_linux_arm64", platform="linux-arm64")
        + api.post_check(
            lambda check, steps: check(
                "fuchsia/third_party/rust/target/aarch64-unknown-linux-gnu"
                in " ".join(steps["ensure packages.ensure_installed"].cmd)
            )
        )
        + api.post_check(post_process.MustRun, "build dependencies for linux-amd64")
        + api.post_check(post_process.MustRun, "build dependencies for linux-arm64")
        + api.post_check(
            post_process.DoesNotRun,
            "build dependencies for linux-amd64.cadical",
        )
        + api.post_check(
            post_process.MustRun,
            "build dependencies for linux-arm64.cadical",
        )
        + api.post_check(
            post_process.MustRun,
            "build dependencies for linux-amd64.boringssl.apply patch",
        )
        + api.post_check(
            post_process.DoesNotRun,
            "build dependencies for linux-arm64.boringssl.apply patch",
        )
        + api.post_check(
            post_process.StepCommandContains,
            "build dependencies for linux-arm64.boringssl.configure",
            [
                "-DCMAKE_SYSTEM_NAME=Linux",
                "-DCMAKE_SYSTEM_PROCESSOR=aarch64",
                "-DCMAKE_C_COMPILER_TARGET=aarch64-linux-gnu",
            ],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "build dependencies for linux-arm64.leantar.cargo build",
            ["-Z", "host-config", "-Z", "target-applies-to-host"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "build dependencies for linux-arm64.leantar.cargo build",
            ["--target", "aarch64-unknown-linux-gnu"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "build dependencies for linux-arm64.leantar.cargo build",
            [
                "--config",
                "target-applies-to-host=false",
                "--config",
                'host.linker="[START_DIR]/cipd/bin/clang"',
            ],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "build dependencies for linux-arm64.leantar.cargo build",
            [
                "--config",
                'target.aarch64-unknown-linux-gnu.linker="[START_DIR]/cipd/bin/clang"',
            ],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "lean.configure",
            ["-DSTAGE1_CMAKE_SYSTEM_PROCESSOR=aarch64"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "lean.configure",
            ["-DSTAGE1_LEAN_PLATFORM_TARGET=aarch64-linux-gnu"],
        )
        + api.post_check(
            lambda check, steps: check(
                any(
                    arg.startswith(
                        '-DSTAGE1_LEAN_WEAK_LEANC_ARGS_TOML="--target=aarch64-linux-gnu",'
                    )
                    for arg in steps["lean.configure"].cmd
                )
            )
        )
        + api.post_check(post_process.DoesNotRun, "lean.verify lean")
        + api.post_check(
            post_process.StepCommandContains,
            "kernels.nanoda_bin.cargo build",
            ["--target", "aarch64-unknown-linux-gnu"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "kernels.con-ron.cargo build",
            [
                "--config",
                'target.aarch64-unknown-linux-gnu.linker="[START_DIR]/cipd/bin/clang"',
            ],
        )
        + api.post_check(post_process.DoesNotRun, "kernels.nanoda_bin.verify")
        + api.post_check(post_process.DoesNotRun, "kernels.con-ron.verify")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("cross_mac_amd64", os_name="mac", arch_name="arm", platform="mac-amd64")
        + api.post_check(
            lambda check, steps: check(
                "fuchsia/third_party/rust/target/x86_64-apple-darwin"
                in " ".join(steps["ensure packages.ensure_installed"].cmd)
            )
        )
        + api.post_check(post_process.MustRun, "build dependencies for mac-arm64")
        + api.post_check(post_process.MustRun, "build dependencies for mac-amd64")
        + api.post_check(
            post_process.DoesNotRun,
            "build dependencies for mac-arm64.cadical",
        )
        + api.post_check(
            post_process.StepCommandContains,
            "build dependencies for mac-amd64.boringssl.configure",
            [
                "-DCMAKE_SYSTEM_NAME=Darwin",
                "-DCMAKE_SYSTEM_PROCESSOR=x86_64",
            ],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "build dependencies for mac-amd64.boringssl.configure",
            ["-DCMAKE_OSX_ARCHITECTURES=x86_64"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "build dependencies for mac-amd64.leantar.cargo build",
            ["--target", "x86_64-apple-darwin"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "build dependencies for mac-amd64.leantar.cargo build",
            ["--config", "target-applies-to-host=false"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "lean.configure",
            [
                "-DSTAGE1_CMAKE_OSX_ARCHITECTURES=x86_64",
                "-DSTAGE1_LEAN_PLATFORM_TARGET=x86_64-apple-darwin",
            ],
        )
        + api.post_check(post_process.DoesNotRun, "lean.verify lean")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("kernels")
        + api.post_check(
            post_process.StepCommandContains,
            "checkout dependencies.checkout nanoda.git remote",
            [f"{FUCHSIA_GITHUB_MIRROR}/ammkrn/nanoda_lib"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "checkout dependencies.checkout nanoda.git checkout",
            ["3a2407216ee84a75f9e1aead6803d0578be06ae7"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "checkout dependencies.checkout con-ron.git remote",
            [f"{FUCHSIA_GITHUB_MIRROR}/leanprover/con-ron"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "checkout dependencies.checkout con-ron.git checkout",
            ["dd8d8218892c871276b1e569d3decbb368bba1b6"],
        )
        + api.post_check(
            post_process.DoesNotRun, "checkout dependencies.checkout con-leche"
        )
        + api.post_check(
            post_process.StepCommandContains,
            "kernels.nanoda_bin.cargo build",
            ["--release", "--locked", "--bin", "nanoda_bin"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "kernels.con-ron.cargo build",
            ["-p", "con-ron", "--bin", "con-ron", "--no-default-features"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "kernels.con-ron.cargo build",
            ["--target", "x86_64-unknown-linux-gnu"],
        )
        + api.post_check(post_process.MustRun, "kernels.nanoda_bin.verify")
        + api.post_check(post_process.MustRun, "kernels.con-ron.verify")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("skip_kernels", skip_kernels=True)
        + api.post_check(
            post_process.DoesNotRun, "checkout dependencies.read kernel pins"
        )
        + api.post_check(post_process.DoesNotRun, "kernels")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("kernel_pins_missing", status="FAILURE")
        + api.step_data(
            "checkout dependencies.read kernel pins",
            api.file.read_text("add_subdirectory(kernel)\n"),
        )
        + api.post_check(post_process.DoesNotRun, "build dependencies for linux-amd64")
        + api.post_process(post_process.StatusFailure)
        + api.post_process(post_process.DropExpectation)
    )
