# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for uploading build and test outputs."""


DEPS = [
    "fuchsia/status_check",
    "fuchsia/toolchain",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/step",
]

PROPERTIES = {}


def RunSteps(api):
    with api.step.nest("ensure_packages"):
        with api.context(infra_steps=True):
            pkgs = api.cipd.EnsureFile()
            cipd_dir = api.path["start_dir"].join("cipd")
            pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
            pkgs.add_package("fuchsia/tools/breakpad/${platform}", "latest", "breakpad")

    # Where we'll build our toolchain
    staging_dir = api.path.mkdtemp("flang")
    pkg_dir = staging_dir.join("flang")
    runtime_dir = pkg_dir.join("lib")

    # Build toolchain here.
    api.file.ensure_directory("create package dirs", runtime_dir)

    RUNTIMES_SPEC = [
        {
            "target": ["x86_64-unknown-fuchsia", "x86_64-fuchsia"],
            # Other selector keys, like "cflags", "ldflags", or "rustflags", go here.
            "runtime": [
                # The path in "dist" should be relative to runtime.json.
                # The "debug" and "breakpad" keys will be filled in automatically.
                {
                    "soname": "libflang_rt.so",
                    "dist": "flang/lib/x86_64-unknown-fuchsia/libflang_rt.so",
                }
            ],
        },
        {
            "target": ["aarch64-unknown-fuchsia", "aarch64-fuchsia"],
            "runtime": [
                {
                    "soname": "libflang_rt.so",
                    "dist": "flang/lib/aarch64-unknown-fuchsia/libflang_rt.so",
                }
            ],
        },
    ]
    api.toolchain.strip_runtimes(
        "generate runtime.json",
        spec=RUNTIMES_SPEC,
        path=pkg_dir.join("lib"),
        build_id_subpath="debug/.build-id",
        readelf=cipd_dir.join("bin", "llvm-readelf"),
        objcopy=cipd_dir.join("bin", "llvm-objcopy"),
        dump_syms=cipd_dir.join("breakpad", "dump_syms", "dump_syms"),
    )

    api.toolchain.trigger_build(
        "flang_toolchain",
        gitiles_repository="https://fuchsia.googlesource.com/third_party/llvm-project",
        gitiles_revision="65577e6e78b89123aeea2699fa67ac5a09318207",
        isolated="527ffd078a64dfa3f93909ba9f8dd8d71617897a",
        builders=[
            "flang_toolchain.core.arm64-debug",
            "flang_toolchain.core.arm64-release",
            "flang_toolchain.core.x64-debug",
            "flang_toolchain.core.x64-release",
        ],
    )


def GenTests(api):
    yield api.status_check.test("full") + api.buildbucket.ci_build()
