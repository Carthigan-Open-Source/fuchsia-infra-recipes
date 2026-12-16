# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.jiri_pin.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import git as git_module, jiri_pin as jiri_pin_module
from RECIPE_MODULES.recipe_engine import properties as properties_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    jiri_pin: jiri_pin_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    git: git_module.TEST_API
    properties: properties_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
  string manifest = 1;
  string element_type = 2;
  string element_name = 3;
  string remote = 4;
  string new_revision = 5;
  bool update_submodule = 6;
  string submodule_path = 7;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    api.jiri_pin.update_pin(
        manifest=props.manifest,
        element_type=props.element_type,
        element_name=props.element_name,
        remote=props.remote,
        new_revision=props.new_revision,
        update_submodule=props.update_submodule,
        submodule_path=props.submodule_path or None,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("project_with_submodule")
        + api.properties(
            InputProperties(
                manifest="manifests/third_party/all",
                element_type="project",
                element_name="third_party/luci-go",
                remote="https://fuchsia.googlesource.com/third_party/luci-go",
                new_revision="deadbeef",
                update_submodule=True,
                submodule_path="third_party/luci-go",
            )
        )
        + api.git.list_submodules(
            "list submodules",
            "submodule.third_party/luci-go.path=third_party/luci-go\n"
            "submodule.third_party/luci-go.url="
            "https://fuchsia.googlesource.com/third_party/luci-go\n"
            "submodule.third_party/luci-go-other.path=third_party/luci-go-other\n"
            "submodule.third_party/luci-go-other.url="
            "https://fuchsia.googlesource.com/third_party/luci-go\n",
        )
        + api.post_process(
            post_process.StepCommandContains,
            "jiri edit",
            ["-project", "third_party/luci-go=deadbeef", "manifests/third_party/all"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update submodule revision",
            ["update-index", "--cacheinfo", "160000,deadbeef,third_party/luci-go"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("import_with_submodule")
        + api.properties(
            InputProperties(
                manifest="manifests/platform_internal",
                element_type="import",
                element_name="vendor/google",
                remote="https://turquoise-internal.googlesource.com/vendor/google",
                new_revision="cafebabe",
                update_submodule=True,
            )
        )
        + api.git.list_submodules(
            "list submodules",
            "submodule.vendor/google.path=vendor/google\n"
            "submodule.vendor/google.url="
            "sso://turquoise-internal/vendor/google.git\n",
        )
        + api.post_process(
            post_process.StepCommandContains,
            "jiri edit",
            ["-import", "vendor/google=cafebabe", "manifests/platform_internal"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update submodule revision",
            ["update-index", "--cacheinfo", "160000,cafebabe,vendor/google"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("without_submodule")
        + api.properties(
            InputProperties(
                manifest="manifests/third_party/all",
                element_type="project",
                element_name="third_party/foo",
                remote="https://fuchsia.googlesource.com/third_party/foo",
                new_revision="12345678",
                update_submodule=False,
            )
        )
        + api.post_process(
            post_process.StepCommandContains,
            "jiri edit",
            ["-project", "third_party/foo=12345678", "manifests/third_party/all"],
        )
        + api.post_process(post_process.DoesNotRun, "update submodule revision")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("no_matching_submodule", status="FAILURE")
        + api.properties(
            InputProperties(
                manifest="manifests/platform_internal",
                element_type="import",
                element_name="vendor/google",
                remote="https://turquoise-internal.googlesource.com/vendor/google",
                new_revision="cafebabe",
                update_submodule=True,
            )
        )
        + api.git.list_submodules("list submodules", "")
        + api.post_process(post_process.SummaryMarkdownRE, "no matching submodule")
        + api.post_process(post_process.DoesNotRun, "update submodule revision")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("multiple_matching_submodules", status="FAILURE")
        + api.properties(
            InputProperties(
                manifest="manifests/platform_internal",
                element_type="import",
                element_name="third_party/luci-go",
                remote="https://fuchsia.googlesource.com/third_party/luci-go",
                new_revision="deadbeef",
                update_submodule=True,
            )
        )
        + api.git.list_submodules(
            "list submodules",
            "submodule.a.path=a\n"
            "submodule.a.url=https://fuchsia.googlesource.com/third_party/luci-go\n"
            "submodule.b.path=b\n"
            "submodule.b.url=https://fuchsia.googlesource.com/third_party/luci-go\n",
        )
        + api.post_process(
            post_process.SummaryMarkdownRE, "multiple matching submodules"
        )
        + api.post_process(post_process.DoesNotRun, "update submodule revision")
        + api.post_process(post_process.DropExpectation)
    )
