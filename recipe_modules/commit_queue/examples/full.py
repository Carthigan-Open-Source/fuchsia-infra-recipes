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
    "include_unrestricted": Property(kind=bool, default=True),
    "include_restricted": Property(kind=bool, default=False),
}


def RunSteps(api, include_unrestricted, include_restricted):
    api.commit_queue.all_tryjobs(
        include_unrestricted=include_unrestricted, include_restricted=include_restricted
    )

    # Repeated call just to check caching works.
    api.commit_queue.all_tryjobs(
        include_unrestricted=include_unrestricted, include_restricted=include_restricted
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
        api.status_check.test("restricted")
        + api.buildbucket.try_build(project=project)
        + api.properties(include_unrestricted=False, include_restricted=True)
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
