# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for updating test duration CIPD packages.

These packages will be rolled into a Fuchsia checkout (by a separate roller
builder) and the historical test duration data will used by testsharder to
produce shards of approximately equal duration.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.update_test_durations import InputProperties

from RECIPE_MODULES.fuchsia import (
    cas_util as cas_util_module,
    cipd_ensure as cipd_ensure_module,
    cipd_util as cipd_util_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
    time as time_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cas_util: cas_util_module.API
    cipd: cipd_module.API
    cipd_ensure: cipd_ensure_module.API
    cipd_util: cipd_util_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    time: time_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

CIPD_REF = "latest"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    # Compute a version for the CIPD packages based on the current timestamp.
    # The same version must be used for all the CIPD packages so that they can
    # be rolled in sync.
    now = api.time.utcnow()
    # E.g. 20220130115959 is 30 January 2022 at 11:59:59 AM.
    cipd_version = now.strftime("%Y%m%d%H%M%S")

    for project in props.projects:
        with api.step.nest(project.name):
            update_project_durations(api, project, cipd_version, props.dry_run)


def update_project_durations(
    api: DEPS,
    project: InputProperties.Project,
    cipd_version: str,
    dry_run: bool,
) -> None:
    previous_version_dir = api.path.mkdtemp(project.name)
    api.cipd.ensure(
        previous_version_dir,
        api.cipd.EnsureFile().add_package(project.cipd_package, CIPD_REF),
    )

    output_dir = api.path.mkdtemp(project.name + "_output")

    update_tool = api.cipd_ensure(
        api.resource("cipd.ensure"),
        "fuchsia/infra/update_test_durations/${platform}",
    )
    api.step(
        "query durations",
        [
            update_tool,
            "run",
            "-previous-version-dir",
            previous_version_dir,
            "-output-dir",
            output_dir,
            "-project",
            project.name,
        ],
    )
    if dry_run:
        api.cas_util.upload(output_dir)
    else:
        api.cipd_util.upload_package(
            project.cipd_package,
            output_dir,
            search_tag={"version": cipd_version},
            refs=[CIPD_REF],
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        props = {
            "projects": [
                {
                    "name": "fuchsia",
                    "cipd_package": "fuchsia/test_durations",
                },
                {
                    "name": "fuchsia-internal",
                    "cipd_package": "fuchsia-internal/test_durations",
                },
            ],
        }
        props.update(kwargs)
        return api.properties(InputProperties(**props))

    yield api.test("basic") + properties()
    yield api.test("dry_run") + properties(dry_run=True)
