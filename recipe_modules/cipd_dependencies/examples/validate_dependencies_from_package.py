# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/cipd_dependencies",
    "fuchsia/status_check",
    "recipe_engine/assertions",
]


def RunSteps(api):
    """Tests for validate_against_package."""
    summary = api.cipd_dependencies.validate_against_package(
        package="abc/def",
        dependencies=["engine_version"],
        package_versions={"engine_version": "engine_version_xyz"},
        dependent_versions={"engine_version": "engine_version_xyz"},
    )
    api.assertions.assertFalse(summary)
    summary = api.cipd_dependencies.validate_against_package(
        package="abc/def",
        dependencies=["engine_version"],
        package_versions={"engine_version": "engine_version_abc"},
        dependent_versions={"engine_version": "engine_version_xyz"},
    )
    api.assertions.assertTrue(summary)


def GenTests(api):
    yield api.status_check.test("default")
