# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/autocorrelator",
    "fuchsia/buildbucket_util",
    "recipe_engine/properties",
    "recipe_engine/step",
]


def RunSteps(api):
    with api.step.nest("autocorrelator context"):
        try:
            with api.autocorrelator.context(ci_base_commit="foo"):
                api.step.empty("failed step", status=api.step.FAILURE)
        except api.step.StepFailure:
            pass

    summary_markdown = "2 tests failed"
    api.autocorrelator.check_ci(
        "check ci",
        base_commit="foo",
        exception=api.step.StepFailure("failure"),
        summary_markdown=summary_markdown,
    )
    api.autocorrelator.check_try(
        "check try",
        change_num=112233,
        builder="fuchsia/try/foo.x64",
        exception=api.step.StepFailure("failure"),
        ignore_failed_build=True,
        ignore_skipped_build=True,
        ignore_skipped_tests=True,
        summary_markdown=summary_markdown,
    )
    api.autocorrelator.check_try(
        "check try with implicit inputs",
        exception=api.step.StepFailure("failure"),
        ignore_skipped_build=True,
        ignore_skipped_tests=True,
        summary_markdown=summary_markdown,
    )
    with api.step.nest("foo") as presentation:
        api.autocorrelator.set_properties(presentation)

    # Cover the different code paths for different StepFailure subclasses.
    api.autocorrelator.compose_exception(api.step.InfraFailure(summary_markdown))
    api.autocorrelator.compose_exception(api.step.StepWarning(summary_markdown))
    raise api.autocorrelator.compose_exception(api.step.StepFailure(summary_markdown))


def GenTests(api):
    check_ci_test_data = {
        "build_id": "123",
        "score": 0.97,
        "commit_dist": 1,
        "is_green": False,
    }
    check_try_test_data = [
        {"build_id": "456", "score": 0.98, "is_green": False},
        {"build_id": "789", "score": 0.0, "is_green": True},
        {"build_id": "987", "score": 0.96, "is_green": False},
        {"build_id": "654", "score": 0.99, "is_green": False},
    ]
    yield api.buildbucket_util.test(
        "basic", tryjob=True, status="failure"
    ) + api.autocorrelator.check_ci(
        "check ci", test_data=check_ci_test_data
    ) + api.autocorrelator.check_try(
        "check try", test_data=check_try_test_data
    ) + api.autocorrelator.check_try(
        "check try with implicit inputs", test_data=check_try_test_data
    ) + api.properties(
        **{"$fuchsia/autocorrelator": {"ci_bucket": "ci", "ci_builder": "foo.x64"}}
    )

    yield api.buildbucket_util.test(
        "skip_ci", tryjob=True, status="failure"
    ) + api.autocorrelator.check_try(
        "check try", test_data=check_try_test_data
    ) + api.autocorrelator.check_try(
        "check try with implicit inputs", test_data=check_try_test_data
    )

    yield api.buildbucket_util.test(
        "no_findings", tryjob=True, status="failure"
    ) + api.autocorrelator.check_ci(
        "check ci", test_data=None
    ) + api.autocorrelator.check_try(
        "check try", test_data=None
    ) + api.autocorrelator.check_try(
        "check try with implicit inputs", test_data=None
    ) + api.properties(
        **{"$fuchsia/autocorrelator": {"ci_bucket": "ci", "ci_builder": "foo.x64"}}
    )

    yield api.buildbucket_util.test(
        "try_no_changes", tryjob=True, gerrit_changes=[], status="failure"
    )
