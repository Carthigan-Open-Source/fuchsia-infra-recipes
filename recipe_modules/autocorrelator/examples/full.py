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
    try:
        with api.autocorrelator.context(
            ci_base_commit="foo",
            ignore_failed_build=True,
            ignore_skipped_build=True,
            ignore_skipped_tests=True,
        ):
            raise api.step.StepFailure("failure")
    except api.step.StepFailure:
        pass

    # Cover the different code paths for different StepFailure subclasses.
    api.autocorrelator._compose_exception(api.step.InfraFailure("failure"))
    api.autocorrelator._compose_exception(api.step.StepWarning("failure"))
    api.autocorrelator._compose_exception(api.step.StepFailure("failure"))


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

    yield (
        api.buildbucket_util.test("basic", tryjob=True)
        + api.autocorrelator.check_ci(check_ci_test_data)
        + api.autocorrelator.check_try(check_try_test_data)
        + api.properties(
            **{"$fuchsia/autocorrelator": {"ci_bucket": "ci", "ci_builder": "foo.x64"}}
        )
    )

    yield (
        api.buildbucket_util.test("skip_ci", tryjob=True)
        + api.autocorrelator.check_try(check_try_test_data)
    )

    yield (
        api.buildbucket_util.test("no_findings", tryjob=True)
        + api.autocorrelator.check_ci(None)
        + api.autocorrelator.check_try(None)
        + api.properties(
            **{"$fuchsia/autocorrelator": {"ci_bucket": "ci", "ci_builder": "foo.x64"}}
        )
    )
    yield api.buildbucket_util.test("try_no_changes", tryjob=True, gerrit_changes=[])
