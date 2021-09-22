# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import copy

from recipe_engine.recipe_api import Property
from recipe_engine.post_process import StepSuccess, StepFailure

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/cipd_dependencies",
    "fuchsia/jiri",
    "fuchsia/status_check",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = {
    "is_package": Property(kind=bool, help="True if this is a package", default=None),
}


def RunSteps(api, is_package):
    """Tests for validate_against_tree."""
    summary = api.cipd_dependencies.validate_against_tree(
        package="abc/def",
        dependencies=["abc/dependency=engine_version"],
        versions_dict={"engine_version": "engine_version_xyz"},
        is_package=is_package,
    )
    if summary:
        api.step("summary", cmd=None).presentation.status = api.step.FAILURE
    else:
        api.step("summary", cmd=None).presentation.status = api.step.SUCCESS


def GenTests(api):
    package_test_data = [
        {
            "name": "abc/dependency",
            "path": "path/abc/dependent",
            "version": "git_revision:dependent_revision_jkl",
            "manifest": "manifest1",
        },
    ]
    yield (
        api.status_check.test("package_dependencies_not_satisfied")
        + api.properties(is_package=True)
        + api.step_data("jiri package", api.jiri.package(package_test_data))
        + api.post_process(StepFailure, "summary")
    )

    package_correct_versions = copy.deepcopy(package_test_data)
    package_correct_versions[0]["version"] = "git_revision:engine_version_xyz"
    yield (
        api.status_check.test("package_dependencies_satisfied")
        + api.properties(is_package=True)
        + api.step_data("jiri package", api.jiri.package(package_correct_versions))
        + api.post_process(StepSuccess, "summary")
    )

    project_test_data = [
        {
            "name": "abc/dependency",
            "path": "path/abc/dependency",
            "revision": "engine_version_abc",
            "manifest": "manifest1",
        }
    ]
    yield (
        api.status_check.test("project_dependencies_not_satisfied")
        + api.properties(is_package=False)
        + api.step_data("jiri project", api.jiri.package(project_test_data))
        + api.post_process(StepFailure, "summary")
    )

    project_correct_versions = copy.deepcopy(project_test_data)
    project_correct_versions[0]["revision"] = "engine_version_xyz"
    yield (
        api.status_check.test("project_dependencies_satisfied")
        + api.properties(is_package=False)
        + api.step_data("jiri project", api.jiri.package(project_correct_versions))
        + api.post_process(StepSuccess, "summary")
    )
