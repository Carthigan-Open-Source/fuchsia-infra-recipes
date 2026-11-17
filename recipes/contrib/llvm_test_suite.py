# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building and running LLVM test-suite."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.llvm_test_suite import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    cmake as cmake_module,
    git_checkout as git_checkout_module,
    ninja as ninja_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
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
    json: json_module.API
    ninja: ninja_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    cipd: cipd_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    target_platform = props.platform or api.cipd_util.platform_name

    with api.step.nest("cipd_packages"), api.context(infra_steps=True):
        cipd_dir = api.path.start_dir / "cipd"
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
        pkgs.add_package(
            "fuchsia/third_party/sysroot/linux", "integration", target_platform
        )
        api.cipd.ensure(cipd_dir, pkgs)

    # Get the toolchain.
    with api.step.nest("toolchain"), api.context(infra_steps=True):
        clang_instance = props.clang_toolchain.instance
        clang_dir = api.path.mkdtemp("clang")

        if props.clang_toolchain.type == "cipd":
            pkgs = api.cipd.EnsureFile()
            pkgs.add_package("fuchsia/third_party/clang/${platform}", clang_instance)
            api.cipd.ensure(clang_dir, pkgs)
        elif props.clang_toolchain.type == "isolated":
            api.cas_util.download(digest=clang_instance, output_dir=clang_dir)
        else:  # pragma: no cover
            assert False, "unsupported clang_toolchain package type"

    test_suite_dir, _ = api.git_checkout(
        props.remote or "https://fuchsia.googlesource.com/third_party/llvm-test-suite"
    )

    build_dir = api.path.start_dir / "test-suite-build"
    api.file.ensure_directory("create test-suite-build dir", build_dir)

    with api.step.nest("test-suite"):
        api.cmake.build_with_ninja(
            src_dir=test_suite_dir,
            build_dir=build_dir,
            cache=test_suite_dir.joinpath("cmake", "caches", "O3.cmake"),
            extra_args=[
                f"-DCMAKE_MAKE_PROGRAM={api.ninja.path}",
                f"-DCMAKE_C_COMPILER={clang_dir.joinpath('bin', 'clang')}",
                f"-DCMAKE_CXX_COMPILER={clang_dir.joinpath('bin', 'clang++')}",
                "-DCMAKE_EXE_LINKER_FLAGS=-ldl -lpthread",
                "-DCMAKE_SHARED_LINKER_FLAGS=-ldl -lpthread",
                f"-DCMAKE_SYSROOT={cipd_dir / target_platform}",
                "-DTEST_SUITE_CXX_ABI=libc++",
            ],
        )
        api.step(
            "test",
            cmd=[
                "vpython3",
                api.resource("llvm-lit.py"),
                "-o",
                api.json.output(leak_to=build_dir / "results.json"),
                build_dir,
            ],
        )

    # TODO(fxbug.dev/3137): upload results.json to catapult


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    repo = "third_party/llvm-test-suite"
    yield (
        api.buildbucket_util.test("cipd", repo=repo)
        + api.properties(
            InputProperties(
                clang_toolchain={
                    "type": "cipd",
                    "instance": api.cipd.make_resolved_version(None),
                }
            )
        )
    )
    yield (
        api.buildbucket_util.test("isolate", repo=repo)
        + api.properties(
            InputProperties(
                clang_toolchain={
                    "type": "isolated",
                    "instance": "abc123",
                },
            )
        )
    )
