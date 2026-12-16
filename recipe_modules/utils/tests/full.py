# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta

from recipe_engine import recipe_api, recipe_test_api, step_data

from RECIPE_MODULES.fuchsia import utils as utils_module
from RECIPE_MODULES.fuchsia.utils import nice_duration, pluralize
from RECIPE_MODULES.recipe_engine import step as step_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    step: step_module.API
    utils: utils_module.API


def RunSteps(api: DEPS) -> None:
    test_retry(api)
    test_nice_duration()
    test_pluralize()
    test_traceback_format_exc(api)


def test_retry(api: DEPS) -> None:
    max_attempts = 2

    call_count = {"count": 0}

    def func_to_retry() -> None:
        call_count["count"] += 1
        api.step.empty("step to retry")
        # Only the last attempt is successful.
        success = call_count["count"] == max_attempts
        if not success:
            raise api.step.StepFailure("step failed")

    api.utils.retry(func_to_retry, max_attempts)
    assert call_count["count"] == max_attempts

    call_count = {"count": 0}

    def raising_func() -> step_data.StepData:
        call_count["count"] += 1
        return api.step.empty("failing step to retry", status=api.step.FAILURE)

    try:
        api.utils.retry(raising_func, max_attempts)
    except api.step.StepFailure:
        pass
    else:  # pragma: no cover
        assert False, "api.utils.retry should raise if the last attempt raises"

    assert call_count["count"] == max_attempts


def test_nice_duration() -> None:
    test_cases = {
        timedelta(seconds=0): "0s",
        timedelta(seconds=0.5): "0.5s",
        timedelta(seconds=1): "1s",
        timedelta(hours=5, seconds=1): "5h 1s",
        timedelta(days=5, minutes=25): "5d 25m",
    }
    for td, expected in test_cases.items():
        actual = nice_duration(td)
        assert actual == expected, f"{actual} != {expected}"


def test_pluralize() -> None:
    assert pluralize("cat", 2) == "2 cats"
    assert pluralize("cat", 1) == "1 cat"
    assert pluralize("cat", 0) == "0 cats"
    assert pluralize("cat", ["Tom"]) == "1 cat"
    assert pluralize("mouse", 2, plural="mice") == "2 mice"


# Test that the interface of traceback_format_exc() stays the same
# whether or not its test mode is enabled.  As a side effect, this
# enables its test mode (prune_tracebacks_for_testing()).
def test_traceback_format_exc(api: DEPS) -> None:
    text = ""
    try:
        raise AssertionError()
    except AssertionError:
        text = api.utils.traceback_format_exc()
    assert isinstance(text, str)
    assert "line " not in text, repr(text)


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")
