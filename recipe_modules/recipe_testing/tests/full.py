# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""API for recipe_engine testing."""

from __future__ import annotations

import datetime
from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.recipe_modules.fuchsia.recipe_testing.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    recipe_testing as recipe_testing_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    path as path_module,
    properties as properties_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    path: path_module.API
    recipe_testing: recipe_testing_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API
    recipe_testing: recipe_testing_module.TEST_API


INLINE_PROPERTIES_PROTO = """
import "recipe_modules/fuchsia/recipe_testing/options.proto";

message InputProperties {
  // Checkout module options.
  recipe_modules.fuchsia.recipe_testing.Options recipe_testing_options = 1;
}
"""

ONE_DAY = int(datetime.timedelta(days=1).total_seconds())
MAX_BUILD_AGE_SECONDS = int(datetime.timedelta(days=28).total_seconds())

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    recipes_path = api.path.start_dir / "recipe_path"

    api.recipe_testing.run_lint(recipes_path, allowlist=r"allowed_module")
    api.recipe_testing.run_unit_tests(recipes_path)

    api.recipe_testing.run_tests(recipes_path, opts=props.recipe_testing_options)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    test = api.recipe_testing

    project = "fuchsia"

    yield (
        api.buildbucket_util.test("recursive_ls")
        + api.recipe_testing.options()
        + api.recipe_testing.commit_queue_config_data(project, "empty")
        + test.affected_recipes_data(
            affected_recipes=[],
            recipe_files=["fuchsia/fuchsia.py", "abc.resources/bar.py", "abc.py"],
        )
    )

    yield (
        api.buildbucket_util.test("recipes_cfg")
        + api.recipe_testing.options()
        + api.recipe_testing.commit_queue_config_data(project, "empty")
        + test.affected_recipes_data(
            affected_recipes=[],
            recipe_files=["a.py", "b.py", "c.py", "d.py", "e.py"],
            changed_files=["infra/config/recipes.cfg"],
        )
    )

    yield (
        api.buildbucket_util.test("recipe_proto")
        + api.recipe_testing.options()
        + api.recipe_testing.commit_queue_config_data(project)
        + test.affected_recipes_data(
            affected_recipes=[],
            changed_files=["recipe_proto/infra/fuchsia.proto"],
        )
    )

    yield (
        api.buildbucket_util.test("no_build_old_build_ignored_build")
        + api.recipe_testing.options()
        + api.recipe_testing.commit_queue_config_data(project)
        + test.affected_recipes_data(["fuchsia"])
        + test.build_data(
            "fuchsia/try/cobalt-x64-linux",
            "cobalt",
            age_seconds=MAX_BUILD_AGE_SECONDS - ONE_DAY,
            skip=True,
        )
        + test.build_data(
            "fuchsia/try/core.x64-debug",
            "fuchsia",
            age_seconds=MAX_BUILD_AGE_SECONDS + ONE_DAY,
        )
        + test.no_build("fuchsia/try/core.arm64-debug")
    )

    yield (
        api.buildbucket_util.test("excluded_buckets")
        + api.recipe_testing.options(
            [api.recipe_testing.project(excluded_buckets=("*try*",))]
        )
        + api.recipe_testing.commit_queue_config_data(project)
        + test.affected_recipes_data(["fuchsia"])
        + api.post_process(
            post_process.MustRun,
            "excluding 3 builders from bucket fuchsia/try",
        )
    )

    yield (
        api.buildbucket_util.test("excluded_builders")
        + api.recipe_testing.options(
            [api.recipe_testing.project(excluded_builders=("*cobalt*",))]
        )
        + api.recipe_testing.commit_queue_config_data(project)
        + test.affected_recipes_data(["fuchsia"])
        + api.post_process(
            post_process.MustRun,
            "excluding 1 builders from bucket fuchsia/try",
        )
    )

    yield (
        api.buildbucket_util.test("two_pass_one_skip")
        + api.recipe_testing.options()
        + api.recipe_testing.commit_queue_config_data(project)
        + test.affected_recipes_data(["fuchsia"])
        + test.build_data("fuchsia/try/cobalt-x64-linux", "cobalt", skip=True)
        + test.build_data(
            "fuchsia/try/core.x64-debug", "fuchsia", cl_cached=True, fake_id=100
        )
        + test.build_data("fuchsia/try/core.arm64-debug", "fuchsia", fake_id=200)
    )

    # A transient `led get-builder` failure is retried rather than failing the
    # build.
    yield (
        api.buildbucket_util.test("led_get_builder_retried")
        + api.recipe_testing.options()
        + api.recipe_testing.commit_queue_config_data(project)
        + test.affected_recipes_data(["fuchsia"])
        + test.build_data("fuchsia/try/cobalt-x64-linux", "cobalt", skip=True)
        + test.build_data(
            "fuchsia/try/core.x64-debug", "fuchsia", cl_cached=True, fake_id=100
        )
        + test.build_data("fuchsia/try/core.arm64-debug", "fuchsia", fake_id=200)
        + api.step_data(
            "launch builds.fuchsia/try/core.x64-debug.led get-builder", retcode=1
        )
        + api.post_process(
            post_process.MustRun,
            "launch builds.fuchsia/try/core.x64-debug.led get-builder (2)",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("fuchsia_recipe_unaffected")
        + api.recipe_testing.options()
        + api.recipe_testing.commit_queue_config_data(project)
        + test.affected_recipes_data(["qemu"])
        + test.build_data("fuchsia/try/cobalt-x64-linux", "cobalt", skip=True)
        + test.build_data("fuchsia/try/core.x64-debug", "fuchsia", skip=True)
        + test.build_data("fuchsia/try/core.arm64-debug", "fuchsia", skip=True)
    )

    yield (
        api.buildbucket_util.test("recipes")
        + api.recipe_testing.options()
        + api.recipe_testing.commit_queue_config_data(project, "recipes-only")
        + test.affected_recipes_data(["recipes"])
        + test.build_data("fuchsia/try/recipes", "recipes")
    )

    yield (
        api.buildbucket_util.test("with_buildbucket")
        + api.recipe_testing.commit_queue_config_data(project)
        + test.affected_recipes_data(["fuchsia"])
        + test.build_data(
            "fuchsia/try/cobalt-x64-linux", "cobalt", skip=True, using_led=False
        )
        + test.build_data(
            "fuchsia/try/core.x64-debug",
            "fuchsia",
            cl_cached=True,
            fake_id=100,
            using_led=False,
        )
        + test.build_data(
            "fuchsia/try/core.arm64-debug",
            "fuchsia",
            fake_id=200,
            using_led=False,
        )
        + test.existing_green_tryjobs(["fuchsia/try/core.arm64-release"])
        # This line only affects coverage. It's sufficiently tested in other
        # modules that use this module.
        + api.recipe_testing.options(
            use_buildbucket=True,
            projects=(api.recipe_testing.project(),),
        )
    )

    yield (
        api.buildbucket_util.test("recipes_with_buildbucket")
        + api.recipe_testing.commit_queue_config_data(project, "recipes-only")
        + test.affected_recipes_data(["recipes"])
        + test.build_data("fuchsia/try/recipes", "recipes", using_led=False)
        + api.recipe_testing.options(use_buildbucket=True)
    )

    yield (
        api.buildbucket_util.test("no_latest_cl")
        + api.recipe_testing.options()
        + api.recipe_testing.commit_queue_config_data(project)
        + test.affected_recipes_data(["fuchsia"])
        + test.build_data("fuchsia/try/core.x64-debug", "fuchsia", cl_cached=True)
        + test.build_data(
            "fuchsia/try/core.arm64-debug",
            "fuchsia",
            num_log_entries=0,
            fake_id=200,
        )
    )

    yield (
        api.buildbucket_util.test("all_green")
        + api.recipe_testing.options()
        + api.recipe_testing.commit_queue_config_data(project)
        + test.affected_recipes_data(["fuchsia"])
        + api.buildbucket.simulated_search_results(
            [
                build_pb2.Build(
                    id=881001,
                    builder=api.recipe_testing.builder_id(
                        "fuchsia/try/core.arm64-debug"
                    ),
                    status=common_pb2.SUCCESS,
                ),
            ],
            "get builders.get green tryjobs (881000)",
        )
        + api.buildbucket.simulated_search_results(
            [
                build_pb2.Build(
                    id=882001,
                    builder=api.recipe_testing.builder_id("fuchsia/try/core.x64-debug"),
                    status=common_pb2.SUCCESS,
                ),
            ],
            "get builders.get green tryjobs (882000)",
        )
    )

    yield (
        api.buildbucket_util.test("depth", status="INFRA_FAILURE")
        + api.recipe_testing.options()
        + api.properties(**{"$fuchsia/recipe_testing": {"recipe_depth": 2}})
    )

    yield (
        api.buildbucket_util.test("filtered_repos")
        + api.recipe_testing.options(
            projects=[
                api.recipe_testing.project(
                    included_repos=["https://fuchsia.googlesource.com/fuchsia"]
                ),
            ],
        )
        + test.affected_recipes_data(["fuchsia"])
        + api.recipe_testing.commit_queue_config_data(project)
    )

    yield (
        api.buildbucket_util.test("mode_allowlist")
        + api.recipe_testing.options()
        + test.affected_recipes_data(["fuchsia"])
        + api.recipe_testing.commit_queue_config_data(project, "mode_allowlist")
    )

    yield (
        api.buildbucket_util.test("restricted")
        + api.recipe_testing.options(
            projects=[
                api.recipe_testing.project(
                    include_unrestricted=False, include_restricted=True
                )
            ],
        )
        + test.affected_recipes_data(["fuchsia"])
        + api.recipe_testing.commit_queue_config_data(project)
    )

    yield (
        api.buildbucket_util.test("location_filters")
        + api.recipe_testing.options()
        + test.affected_recipes_data(["fuchsia"])
        + api.recipe_testing.commit_queue_config_data(project, "location_filters")
    )
