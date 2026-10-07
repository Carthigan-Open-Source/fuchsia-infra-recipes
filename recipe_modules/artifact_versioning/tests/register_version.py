# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import artifact_versioning as artifact_versioning_module
from RECIPE_MODULES.recipe_engine import step as step_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    artifact_versioning: artifact_versioning_module.API
    step: step_module.API


def RunSteps(api: DEPS) -> None:
    # These may raise a StepFailure, depending on the test.
    try:
        api.artifact_versioning.register_version(
            repository="foo-repo",
            previous_version="0.20200101.1.1",
            version="0.20200101.1.2",
            dryrun=False,
        )
    except api.step.StepFailure as e:
        api.step.empty(f"caught exception: {e}")
    try:
        api.artifact_versioning.register_version(
            repository="foo-repo-no-previous-version",
            previous_version=None,
            version="0.20200101.1.2",
            dryrun=False,
        )
    except api.step.StepFailure as e:
        api.step.empty(f"caught exception: {e}")
    try:
        api.artifact_versioning.register_version(
            repository="foo-repo-dryrun",
            previous_version="0.20200101.1.1",
            version="0.20200101.1.2",
            dryrun=True,
        )
    except api.step.StepFailure as e:
        api.step.empty(f"caught exception: {e}")

    # These should not raise any Exceptions.
    result = api.artifact_versioning.register_version(
        repository="foo-repo-suppress-errors",
        previous_version="0.20200101.1.1",
        version="0.20200101.1.2",
        dryrun=False,
        suppress_errors=True,
    )
    api.step.empty(f"return code: {result.retcode}")
    result = api.artifact_versioning.register_version(
        repository="foo-repo-suppress-errors-no-previous-version",
        previous_version=None,
        version="0.20200101.1.2",
        dryrun=False,
        suppress_errors=True,
    )
    api.step.empty(f"return code: {result.retcode}")
    result = api.artifact_versioning.register_version(
        repository="foo-repo-suppress-errors-dryrun",
        previous_version="0.20200101.1.1",
        version="0.20200101.1.2",
        dryrun=True,
        suppress_errors=True,
    )
    api.step.empty(f"return code: {result.retcode}")


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")

    yield (
        api.test("failing")
        + api.step_data(
            "register release version with update server",
            retcode=1,
        )
        + api.step_data(
            "register release version with update server (2)",
            retcode=1,
        )
        + api.step_data(
            "register release version with update server (3)",
            retcode=1,
        )
        + api.step_data(
            "register release version with update server (4)",
            retcode=1,
        )
        + api.step_data(
            "register release version with update server (5)",
            retcode=1,
        )
        + api.step_data(
            "register release version with update server (6)",
            retcode=1,
        )
    )
