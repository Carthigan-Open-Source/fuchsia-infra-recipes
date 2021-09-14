# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.post_process import StatusSuccess
from recipe_engine.recipe_api import Property

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/commit_queue",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/properties",
]

PROPERTIES = {
    "include_public": Property(kind=bool, default=True),
    "include_private": Property(kind=bool, default=False),
}


def RunSteps(api, include_public, include_private):
    api.commit_queue.all_tryjobs(
        include_public=include_public, include_private=include_private
    )

    # Repeated call just to check caching works.
    api.commit_queue.all_tryjobs(
        include_public=include_public, include_private=include_private
    )


def GenTests(api):
    project = "project"
    yield (
        api.status_check.test("basic")
        + api.buildbucket.try_build(project=project)
        + api.commit_queue.test_data(project)
        + api.post_process(StatusSuccess)
    )

    yield (
        api.status_check.test("private")
        + api.buildbucket.try_build(project=project)
        + api.properties(include_public=False, include_private=True)
        + api.commit_queue.test_data(project)
        + api.post_process(StatusSuccess)
    )

    yield (
        api.status_check.test("includable_only")
        + api.buildbucket.try_build(project=project)
        + api.commit_queue.test_data(project, "includable_only")
        + api.post_process(StatusSuccess)
    )

    yield (
        api.status_check.test("mode_allowlist")
        + api.buildbucket.try_build(project=project)
        + api.commit_queue.test_data(project, "mode_allowlist")
        + api.post_process(StatusSuccess)
    )
