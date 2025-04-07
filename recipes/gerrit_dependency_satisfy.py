# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for voting Dependency_Satisfied +1 on CLs which has all their dependencies submitted."""

from PB.recipes.fuchsia.gerrit_dependency_satisfy import InputProperties

DEPS = [
    "fuchsia/gerrit_dependency_satisfy",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    return api.gerrit_dependency_satisfy(
        opts=props.gerrit_dependency_satisfy_options,
        dry_run=props.dry_run,
    )


def GenTests(api):
    yield (
        api.test("default")
        + api.gerrit_dependency_satisfy.options("test-review.googlesource.com")
        + api.gerrit_dependency_satisfy.changes_query_test_data("test")
        + api.gerrit_dependency_satisfy.change_detail_messages("test")
        + api.gerrit_dependency_satisfy.get_dependency_status_test_data(
            "test", "I542243", "fuchsia"
        )
        + api.gerrit_dependency_satisfy.get_dependency_status_test_data(
            "test", "I543343", "test"
        )
        + api.gerrit_dependency_satisfy.set_satisfied("test")
    )
