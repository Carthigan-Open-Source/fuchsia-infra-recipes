# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.


from PB.recipe_modules.fuchsia.gerrit_dependency_satisfy.tests.full import (
    InputProperties,
)

DEPS = [
    "fuchsia/gerrit_dependency_satisfy",
    "recipe_engine/properties",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    api.gerrit_dependency_satisfy(
        opts=props.gerrit_dependency_satisfy_options,
        dry_run=props.dry_run,
    )


def GenTests(api):
    yield (
        api.test("dry_run_multiple")
        + api.gerrit_dependency_satisfy.options(
            "fuchsia-review.googlesource.com",
            "test-review.googlesource.com",
        )
        + api.properties(dry_run=True)
        + api.gerrit_dependency_satisfy.changes_query_test_data("fuchsia")
        + api.gerrit_dependency_satisfy.changes_query_test_data("test")
        + api.gerrit_dependency_satisfy.change_detail_messages("fuchsia")
        + api.gerrit_dependency_satisfy.change_detail_messages("test")
        + api.gerrit_dependency_satisfy.get_dependency_status_test_data(
            "fuchsia", "I13567", "fuchsia"
        )
        + api.gerrit_dependency_satisfy.get_dependency_status_test_data(
            "test", "I542243", "fuchsia"
        )
        + api.gerrit_dependency_satisfy.get_dependency_status_test_data(
            "test", "I543343", "test"
        )
    )

    yield (
        api.test("test_submission")
        + api.gerrit_dependency_satisfy.options(
            "test-review.googlesource.com",
        )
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

    yield (
        api.test("test_submission_change_id_not_found")
        + api.gerrit_dependency_satisfy.options(
            "test-review.googlesource.com",
            max_attempts=1,
        )
        + api.gerrit_dependency_satisfy.changes_query_test_data("test")
        + api.gerrit_dependency_satisfy.change_detail_messages("test")
        + api.gerrit_dependency_satisfy.get_dependency_status_failed_test_data(
            "test", "I543343", "test"
        )
        + api.gerrit_dependency_satisfy.send_comments("test")
    )

    yield (
        api.test("test_already_found_bad_change_id")
        + api.gerrit_dependency_satisfy.options(
            "test-review.googlesource.com",
            max_attempts=1,
        )
        + api.gerrit_dependency_satisfy.changes_query_test_data("test")
        + api.gerrit_dependency_satisfy.change_detail_messages("test", True)
    )

    yield (
        api.test("test_submission_with_repeat_duration_seconds")
        + api.gerrit_dependency_satisfy.options(
            "test-review.googlesource.com",
            repeat_duration_seconds=3,
        )
        + api.gerrit_dependency_satisfy.changes_query_test_data("test", iteration=0)
        + api.gerrit_dependency_satisfy.change_detail_messages("test", iteration=0)
        + api.gerrit_dependency_satisfy.get_dependency_status_test_data(
            "test", "I542243", "fuchsia", iteration=0
        )
        + api.gerrit_dependency_satisfy.get_dependency_status_test_data(
            "test", "I543343", "test", iteration=0
        )
        + api.gerrit_dependency_satisfy.set_satisfied("test", iteration=0)
    )

    yield (
        api.test("test_malformed_depends_on_footer")
        + api.gerrit_dependency_satisfy.options("test-review.googlesource.com")
        + api.gerrit_dependency_satisfy.changes_query_test_data("test")
        + api.gerrit_dependency_satisfy.change_detail_messages_with_malformed_depends_on_footer(
            "test"
        )
        + api.gerrit_dependency_satisfy.send_comments("test")
    )
