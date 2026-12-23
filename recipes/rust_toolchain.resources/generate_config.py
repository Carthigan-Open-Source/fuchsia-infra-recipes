#!/usr/bin/env python3
# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import argparse
import glob
import json
import os
import platform
import sys
import tempfile
from collections import OrderedDict
from os import getcwd, path
from pathlib import Path

DEFAULT_TOOLS = [
    "cargo",
    "cargo-fmt",
    "cargo-miri",
    "clippy",
    "llvm-tools",
    "miri",
    "rust-analyzer",
    "rust-analyzer-proc-macro-srv",
    "rust-src",
    "rustc-dev",
    "rustdoc",
    "rustfmt",
    # FIXME: Remove "src" once all branches (including stable) include
    # https://github.com/rust-lang/rust/pull/162423, which renamed the
    # `src` install step to `rust-src`.
    "src",
]

FUCHSIA_TRIPLE_TO_GN_ARCH = {
    "aarch64-unknown-fuchsia": "arm64",
    "riscv64gc-unknown-fuchsia": "riscv64",
    "x86_64-unknown-fuchsia": "x64",
}
FUCHSIA_TRIPLES = list(FUCHSIA_TRIPLE_TO_GN_ARCH.keys())
FUCHSIA_RUNTIME_TARGETS = [
    ("aarch64-unknown-fuchsia",),
    ("riscv64gc-unknown-fuchsia", "riscv64-unknown-fuchsia"),
    ("x86_64-unknown-fuchsia",),
]


CMAKE_SETTINGS = """
cflags = "{cflags}"
cxxflags = "{cxxflags}"
ldflags = "{ldflags}"
"""

BOOTSTRAP_CONFIG = """
# Use our own compiler as stage0 for bootstrapping, rather than downloading
cargo = "{stage0}/bin/cargo"
rustc = "{stage0}/bin/rustc"
rustfmt = "{stage0}/bin/rustfmt"
"""

BUILD_CONFIG = """
change-id = 129295

[llvm]
download-ci-llvm = false
optimize = true
thin-lto = {llvm_thinlto}
ninja = true
libzstd = true
targets = "AArch64;ARM;RISCV;WebAssembly;X86"
experimental-targets = ""
{cmake_settings}
use-libcxx = true
# TODO(https://github.com/rust-lang/rust/issues/94983)
# We shouldn't have to set this to false to enable statically linking libc++
static-libstdcpp = false
assertions = {llvm_assertions}

[build]
ccache = {ccache}
target = [{target}]
{host_triple}
build-dir = "fuchsia-build"
submodules = false
docs = false
extended = true
cargo-native-static = true
tools = [{tools}]
{bootstrap}
{windows_rc}

[install]
prefix = "{prefix}"
sysconfdir = "etc"

[rust]
download-rustc = false
optimize = true
codegen-units = 1
codegen-units-std = 1
channel = "{channel}"
lld = false
llvm-libunwind = "in-tree"
jemalloc = {jemalloc}
{rust_thinlto}
verbose-tests = true
deny-warnings = false
debug-logging = {llvm_assertions}

# Enable full debuginfo for libstd.
debuginfo-level-std = 2

[dist]
"""

TARGET_CONFIG = """
[target.{triple}]
cc = "{cc}"
cxx = "{cxx}"
ar = "{ar}"
ranlib = "{ranlib}"
linker = "{linker}"
profiler = {profiler}
llvm-has-rust-patches = {llvm_has_rust_patches}
"""

# This uses % formatting to avoid interactions with the brace syntax used in bash.
TOOL_WRAPPER_SCRIPT = """#!/bin/bash

fail() {
    cat >&2 <<EOF
FATAL: Detected system library path '$1' in the linker search directory.
       This leads to interactions between Fuchsia sysroot linker scripts
       and system libraries that cause horribly confusing linker errors,
       so we're going to error here instead.
EOF
    exit 1
}

# Check for system paths.
# For now we only look for paths likely to be hit on Linux.
shopt -s extglob
for arg in "$@"; do
    case "$arg" in
        ?(-L)/lib) fail "$arg"; break;;
        ?(-L)/usr/lib) fail "$arg"; break;;
        ?(-L)/usr/lib/*) fail "$arg"; break;;
    esac
done

exec %(linker)s %(flags)s "$@"
"""


def _cflags(sysroot):
    return "--sysroot=%s" % sysroot


def _cxxflags(sysroot):
    return "--sysroot=%s -stdlib=libc++" % sysroot


def _ldflags(args, sysroot):
    return "--sysroot=%s" % sysroot + (
        " -L%s" % path.join(args.clang_prefix, "lib") if "apple" in args.host else ""
    )


def clang_tool(args, tool, flags=None, mode="", triple=""):
    tool_binary = path.join(args.clang_prefix, "bin", tool) + (
        ".exe" if "windows" in args.host else ""
    )

    # FIXME(https://github.com/rust-lang/cargo/issues/4423): Cargo does not correctly set
    # `RUSTFLAGS` when cross compiling with the `--target` flag. To avoid that, we'll create wrapper
    # scripts to include the necessary arguments (e.g. --sysroot).
    if flags:
        if not args.temp_dir:
            fd, name = tempfile.mkstemp()
            with os.fdopen(fd, "w") as f:
                f.write(TOOL_WRAPPER_SCRIPT % dict(linker=tool_binary, flags=flags))
        else:
            name = path.join(args.temp_dir, f"{tool}_{mode}_{triple}_wrapper")
            with open(name, "w") as f:
                f.write(TOOL_WRAPPER_SCRIPT % dict(linker=tool_binary, flags=flags))
        os.chmod(name, 0o775)
        return name
    return tool_binary


def generate_config_toml(args):
    if args.thinlto is None:
        args.thinlto = "linux" in args.host and args.channel in ["nightly", "dev"]

    targets = args.targets.split(",")
    if "windows" in args.host:
        # don't build fuchsia targets on windows
        pass
    elif "apple" in args.host:
        # TODO(https://fxbug.dev/126336): fix riscv64gc-unknown-fuchsia build on mac
        targets += [t for t in FUCHSIA_TRIPLES if t != "riscv64gc-unknown-fuchsia"]
    else:
        targets += FUCHSIA_TRIPLES
    tools = args.tools.split(",")

    def string_list(items):
        return ", ".join('"%s"' % item for item in items)

    build_config = {}
    is_win = "windows" in args.host
    if is_win:
        build_config["CMAKE_SYSROOT"] = args.host_sysroot
    if args.zlib_path:
        zlib_path = Path(args.zlib_path)
        build_config["ZLIB_INCLUDE_DIR"] = zlib_path / "include"
        build_config["ZLIB_LIBRARY"] = (
            zlib_path / "lib" / ("zs.lib" if is_win else "libz.a")
        )
    if args.zstd_path:
        zstd_path = Path(args.zstd_path)
        build_config["zstd_INCLUDE_DIR"] = zstd_path / "include"
        build_config["zstd_LIBRARY"] = (
            zstd_path / "lib" / ("zstd_static.lib" if is_win else "libzstd.a")
        )
    build_config_str = ""
    for key, item in build_config.items():
        build_config_str += f' {key}="{item}",'
    cmake_fragment = ""
    if build_config_str:
        build_config_str = build_config_str[:-1]
        build_config_str = "{ " + build_config_str + " }"
        cmake_fragment += f"build-config = {build_config_str}\n"
    if not is_win:
        cmake_fragment += CMAKE_SETTINGS.format(
            cflags=_cflags(args.host_sysroot),
            cxxflags=_cxxflags(args.host_sysroot),
            ldflags=_ldflags(args, args.host_sysroot)
            + ("" if "apple" in args.host else " -static-libstdc++"),
        )

    config_toml = BUILD_CONFIG.format(
        prefix=args.prefix,
        jemalloc=str("windows" not in args.host).lower(),
        cmake_settings=cmake_fragment,
        llvm_thinlto=str(args.thinlto).lower(),
        llvm_assertions=str(args.llvm_assertions).lower(),
        rust_thinlto='lto = "thin"' if args.thinlto else "",
        target=string_list(targets),
        channel=args.channel,
        tools=string_list(tools),
        # For windows specify that host is msvc not mingw
        host_triple=(
            'build = "x86_64-pc-windows-msvc"' if "windows" in args.host else ""
        ),
        bootstrap=BOOTSTRAP_CONFIG.format(stage0=args.stage0) if args.stage0 else "",
        windows_rc=f'windows-rc = "{clang_tool(args, "llvm-rc")}"'
        if "windows" in args.host and args.override_windows_rc
        else "",
        ccache="false" if args.ccache is None else f'"{args.ccache}"',
    )
    for target in targets:
        cflags = None
        cxxflags = None
        ldflags = None
        if args.host == target.lower():
            cflags = _cflags(args.host_sysroot)
            cxxflags = _cxxflags(args.host_sysroot)
            ldflags = _ldflags(args, args.host_sysroot)
        cc = clang_tool(args, "clang", cflags, mode="cfg_cc", triple=target.lower())
        cxx = clang_tool(
            args, "clang++", cxxflags, mode="cfg_cxx", triple=target.lower()
        )
        linker = clang_tool(
            args, "clang++", ldflags, mode="cfg_linker", triple=target.lower()
        )
        ar = clang_tool(args, "llvm-ar", mode="cfg", triple=target.lower())
        if "fuchsia" in target:
            linker = clang_tool(args, "ld.lld", mode="cfg", triple=target.lower())
        elif "windows" in target:
            cc = cxx = clang_tool(args, "clang-cl", mode="cfg", triple=target.lower())
            linker = clang_tool(args, "lld-link", mode="cfg", triple=target.lower())
            ar = clang_tool(args, "llvm-lib", mode="cfg", triple=target.lower())

        config_toml += TARGET_CONFIG.format(
            triple=target,
            cc=cc,
            cxx=cxx,
            ar=ar,
            ranlib=clang_tool(args, "llvm-ranlib", mode="cfg", triple=target.lower()),
            linker=linker,
            # Enabling the profiler for wasm caused the build to fail, so we
            # disable it for now.
            profiler="false" if "wasm" in target else "true",
            llvm_has_rust_patches="false" if args.llvm_is_vanilla else "true",
        )
    print(config_toml.replace("\\", "/"))


def generate_env(args):
    env: OrderedDict[str, str | int] = OrderedDict()
    env["RUST_BACKTRACE"] = 1

    if args.revision:
        env["CFG_VERSION"] = args.revision

    # Tell bootstrap binary not to link to system libs.
    env["LZMA_API_STATIC"] = 1

    # FIXME(https://github.com/llvm/llvm-project/pull/66698): `miri` depends on `libffi`, which uses
    # `$CC --print-prog-name=ld` to find the linker. We don't have `ld` in our environment, so it
    # causes miri to fail. Explicitly pass in our linker with `LD`, but we should be able to remove
    # it once that PR lands and it is rolled into the LLVM we're using to compile Rust.
    env["LD"] = clang_tool(args, "ld.lld", mode="env", triple=args.host)

    # Configure Fuchsia targets.
    for target, gn_arch in list(FUCHSIA_TRIPLE_TO_GN_ARCH.items()):
        triple_lower = target.replace("-", "_").lower()
        triple_upper = triple_lower.upper()
        clang_target = target.replace("riscv64gc", "riscv64")

        env["AR_%s" % triple_lower] = clang_tool(
            args, "llvm-ar", mode="env", triple=triple_lower
        )
        env["CC_%s" % triple_lower] = clang_tool(
            args, "clang", mode="env", triple=triple_lower
        )
        env["CXX_%s" % triple_lower] = clang_tool(
            args, "clang++", mode="env", triple=triple_lower
        )
        env["CFLAGS_%s" % triple_lower] = "--target=%s --sysroot=%s -I%s" % (
            clang_target,
            path.join(args.sdk_dir, "arch", gn_arch, "sysroot"),
            path.join(args.sdk_dir, "pkg", "fdio", "include"),
        )
        env["CXXFLAGS_%s" % triple_lower] = "--target=%s --sysroot=%s -I%s" % (
            clang_target,
            path.join(args.sdk_dir, "arch", gn_arch, "sysroot"),
            path.join(args.sdk_dir, "pkg", "fdio", "include"),
        )
        env["LDFLAGS_%s" % triple_lower] = "--target=%s --sysroot=%s -L%s" % (
            clang_target,
            path.join(args.sdk_dir, "arch", gn_arch, "sysroot"),
            path.join(args.sdk_dir, "arch", gn_arch, "lib"),
        )
        env["CARGO_TARGET_%s_AR" % triple_upper] = clang_tool(
            args, "llvm-ar", mode="env", triple=triple_lower
        )

        # Some arguments may not be need, which will break the command line
        # if they are empty strings. So make the args list and append as needed.
        args_list = [
            "-Clink-arg=--sysroot=%s"
            % path.join(args.sdk_dir, "arch", gn_arch, "sysroot"),
            "-Lnative=%s/lib" % path.join(args.sdk_dir, "arch", gn_arch, "sysroot"),
            "-Lnative=%s" % path.join(args.sdk_dir, "arch", gn_arch, "lib"),
            "-Cpanic=abort",
            "-Cforce-unwind-tables=yes",
        ]

        # We need to enable SCS if we're on an arch that supports it.
        if gn_arch == "riscv64" or gn_arch == "arm64":
            args_list.append("-Zsanitizer=shadow-call-stack")
        # Aarch64 also needs to set fixed-x18 for SCS.
        if gn_arch == "arm64":
            args_list.append("-Zfixed-x18")

        env["CARGO_TARGET_%s_RUSTFLAGS" % triple_upper] = " ".join(args_list)

    target_sysroots = {
        "aarch64-unknown-linux-gnu": args.linux_arm64_sysroot or args.linux_sysroot,
        "x86_64-unknown-linux-gnu": args.linux_amd64_sysroot or args.linux_sysroot,
        "riscv64-unknown-linux-gnu": args.linux_riscv64_sysroot or args.linux_sysroot,
    }
    if args.darwin_sysroot:
        target_sysroots.update({"aarch64-apple-darwin": args.darwin_sysroot})
        target_sysroots.update({"x86_64-apple-darwin": args.darwin_sysroot})
    if args.win_sysroot:
        target_sysroots.update({"x86_64-pc-windows-msvc": args.win_sysroot})

    # Configure non-Fuchsia target sysroots.
    for target in args.targets.split(","):
        clang_target = target.replace("riscv64gc", "riscv64")
        # These are the only targets we define a sysroot for.
        if not ("linux" in target or "apple" in target):
            continue
        sysroot = target_sysroots[clang_target]
        assert sysroot, f"Sysroot path not supplied for target {target}"
        arch = clang_target.split("-")[0]
        if "linux" in target:
            assert any(
                p.startswith(f"{arch}-")
                for p in os.listdir(os.path.join(sysroot, "lib"))
            ), f"Sysroot does not appear to support {arch}"

        triple_lower = target.replace("-", "_").lower()
        triple_upper = triple_lower.upper()
        env["CC_%s" % triple_lower] = clang_tool(
            args, "clang", _cflags(sysroot), mode="env", triple=triple_lower
        )
        env["CXX_%s" % triple_lower] = clang_tool(
            args, "clang++", _cxxflags(sysroot), mode="env", triple=triple_lower
        )
        env["CFLAGS_%s" % triple_lower] = " ".join(
            ["--target=" + clang_target, "--sysroot=" + sysroot]
            # TODO(https://fxbug.dev/69260): Find a longer-term solution.
            + (["-mno-outline-atomics"] if "aarch64" in target else [])
        )
        env["CXXFLAGS_%s" % triple_lower] = "--target=%s --sysroot=%s" % (
            clang_target,
            sysroot,
        )
        env["LDFLAGS_%s" % triple_lower] = "--target=%s --sysroot=%s" % (
            clang_target,
            sysroot,
        ) + (" -fuse-ld=lld" if "apple" not in target else "")
        env["CARGO_TARGET_%s_AR" % triple_upper] = clang_tool(
            args, "llvm-ar", mode="env", triple=triple_lower
        )
        env["CARGO_TARGET_%s_RUSTFLAGS" % triple_upper] = " ".join(
            [
                "-Clink-arg=--target=%s" % clang_target,
                "-Clink-arg=--sysroot=%s" % sysroot,
                # In the cases where we link libc++ we need to let the driver (clang++) use
                # its knowledge of other dependencies, like libunwind. This only happens
                # when building for host (linking to libLLVM), but we specify this flag for
                # all non-Fuchsia targets for now.
                "-Cdefault-linker-libraries=yes",
            ]
            + (
                [
                    "-Clink-arg=-fuse-ld=lld",
                    "-Clink-arg=-static-libstdc++",
                ]
                if "apple" not in target
                else []
            )
        )

    # FIXME(http://b/326089386): Rust appears to have an issue generating the
    # right target triple for riscv32imc when compiling code with clang.
    # Explicitly specify the target to get the build to work while we figure
    # out how to fix upstream rust.
    env["CFLAGS_riscv32imc_unknown_none_elf"] = (
        "-ffunction-sections -fdata-sections --target=riscv32"
    )

    for key, val in list(env.items()):
        if args.eval:
            print('export {}="{}"'.format(key, val).replace("\\", "/"))
        else:
            print("{}={}".format(key, val).replace("\\", "/"))


def generate_runtimes_spec(args):
    """
    Unused argument `args` required to preserve usage pattern:
    ```
    parser_env.set_defaults(func=generate_env)
    parser_runtime.set_defaults(func=generate_runtimes_spec)

    args = parser.parse_args()
    args.func(args)
    ```
    """
    runtimes = []
    for dynlink_flags in [[], ["-Cprefer-dynamic"]]:
        for targets in FUCHSIA_RUNTIME_TARGETS:
            if "apple" in args.host and targets[0] == "riscv64gc-unknown-fuchsia":
                # TODO(https://fxbug.dev/126336): fix riscv64gc-unknown-fuchsia build on mac
                continue
            runtime = []
            if dynlink_flags:
                for lib in ["libstd", "libtest"]:
                    # The runtimes module will expand this wildcard
                    # (it must match exactly one file.)
                    pattern = "rustlib/%s/lib/%s-*.so" % (targets[0], lib)
                    matches = glob.glob(os.path.join(args.prefix, "lib", pattern))
                    if "libtest" == lib and len(matches) == 0:
                        # TODO: http://fxbug.dev/318746783 - libtest might be missing due to recent
                        # upstream changes. Hopefully we can remove this branch once things are
                        # settled.
                        continue
                    runtime.append(
                        {
                            "dist": pattern,
                            "name": lib,
                        }
                    )
            runtimes.append(
                {
                    "target": targets,
                    "rustflags": dynlink_flags,
                    "runtime": runtime,
                }
            )
    print(json.dumps(runtimes))


def str_to_bool(value):
    if isinstance(value, bool):
        return value
    value = value.lower()
    if value in ["yes", "true", "y"]:
        return True
    elif value in ["no", "false", "n"]:
        return False
    else:
        raise argparse.ArgumentTypeError("Boolean value expected.")


def main():
    systems = {
        "Linux": "unknown-linux-gnu",
        "Darwin": "apple-darwin",
        "Windows": "pc-windows",
    }
    host = f"{platform.machine()}-{systems[platform.system()]}".replace(
        # Convert the arch returned by uname on Macs to the LLVM spelling.
        "arm64",
        "aarch64",
    )

    parser = argparse.ArgumentParser()
    parser.set_defaults(host=host)

    subparsers = parser.add_subparsers()
    parser_config = subparsers.add_parser("config_toml")
    parser_env = subparsers.add_parser("environment")
    parser_runtime = subparsers.add_parser("runtime")

    for subcommand in [parser_config, parser_env]:
        subcommand.add_argument(
            "--stage0",
            help="path to stage0 toolchain, will download from upstream by default",
        )
        subcommand.add_argument(
            "--targets",
            help="comma-separated list of targets to build for, in addition to Fuchsia",
            required=True,
        )
        subcommand.add_argument(
            "--clang-prefix", help="path to clang toolchain", required=True
        )
        subcommand.add_argument(
            "--override-windows-rc",
            type=str_to_bool,
            help="override default windows rc executable",
            required=True,
        )

    parser_config.add_argument("--prefix", help="installation prefix", required=True)
    parser_config.add_argument(
        "--llvm-assertions",
        action="store_true",
        help="enable LLVM assertions",
    )
    parser_config.add_argument(
        "--host-sysroot", help="path to host sysroot", required=True
    )
    parser_config.add_argument(
        "--llvm-is-vanilla",
        action="store_true",
        help="set if using upstream LLVM",
        required=False,
    )
    parser_config.add_argument(
        "--thinlto",
        action="store_true",
        help="enable thinlto (enabled by default on linux nightly builds)",
    )
    parser_config.add_argument(
        "--channel",
        help="what compiler channel to build: dev, nightly, beta, or stable",
        default="nightly",
    )
    parser_config.add_argument(
        "--tools",
        help="comma-separated list of tools to build",
        default=",".join(DEFAULT_TOOLS),
    )
    parser_config.add_argument(
        "--zlib-path",
        help="path to zlib install directory",
        default="",
    )
    parser_config.add_argument(
        "--zstd-path",
        help="path to ZSTD install directory",
        default="",
    )
    parser_config.add_argument(
        "--temp-dir",
        help="path to dir that store temporary toolchain wrapper",
        default="",
    )
    parser_config.add_argument(
        "--ccache",
        default=None,
        help="path to the ccache-compatible binary in PATH, or omit to disable",
    )
    parser_config.set_defaults(func=generate_config_toml)

    parser_env.add_argument("--source", help="rust source path", default=getcwd())
    parser_env.add_argument("--sdk-dir", help="path to Fuchsia SDK", required=True)
    parser_env.add_argument("--linux-sysroot", help="path to Linux sysroot")
    parser_env.add_argument(
        "--linux-amd64-sysroot",
        help="path to Linux amd64 sysroot (overrides --linux-sysroot)",
    )
    parser_env.add_argument(
        "--linux-arm64-sysroot",
        help="path to Linux arm64 sysroot (overrides --linux-sysroot)",
    )
    parser_env.add_argument(
        "--linux-riscv64-sysroot",
        help="path to Linux riscv64 sysroot (overrides --linux-sysroot)",
    )
    parser_env.add_argument(
        "--darwin-sysroot", help="path to Darwin sysroot, if building on Mac"
    )
    parser_env.add_argument(
        "--win-sysroot", help="path to Windows sysroot, if building on Windows"
    )
    parser_env.add_argument("--revision", help="git commit of Rust repository")
    parser_env.add_argument(
        "--eval",
        default=False,
        action="store_true",
        help="format output for evaluating in a terminal",
    )
    parser_env.add_argument(
        "--temp-dir",
        help="path to dir that store temporary toolchain wrapper",
        default="",
    )

    parser_env.set_defaults(func=generate_env)
    parser_runtime.set_defaults(func=generate_runtimes_spec)
    # TODO: http://fxbug.dev/318746783 - Maybe remove this option. It's
    # currently defaulted to reduce churn on the local workflow, but that could
    # be a bit error-prone.
    parser_runtime.add_argument(
        "--prefix", help="installation prefix", default="install/fuchsia-rust"
    )

    args = parser.parse_args()
    args.func(args)

    return 0


if __name__ == "__main__":
    sys.exit(main())
