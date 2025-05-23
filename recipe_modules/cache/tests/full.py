# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from recipe_engine.post_process import SummaryMarkdown

DEPS = [
    "fuchsia/cache",
    "recipe_engine/context",
    "recipe_engine/path",
    "recipe_engine/step",
]


def RunSteps(api):
    with api.cache.guard(cache="example"):
        api.step("echo", ["echo", "hello"])

    # Reentrancy should be allowed.
    with api.cache.guard(cache="example"):
        with api.cache.guard(cache="example"):
            pass

    try:
        with api.cache.guard(cache="failing"):
            api.step.empty("failing step", status=api.step.FAILURE)
    except api.step.StepFailure:
        pass

    # It shouldn't be allowed to enter a cache context while cwd is set to the
    # cache's directory.
    with api.context(cwd=api.path.cache_dir / "cwd_cache"):
        try:
            with api.cache.guard(cache="cwd_cache"):
                assert False  # pragma: no cover
        except ValueError:
            pass


def GenTests(api):
    yield (
        api.test("default")
        + api.path.exists(api.path.cache_dir.joinpath("example", ".GUARD_FILE"))
    )

    yield (
        api.test("error_while_purging", status="FAILURE")
        + api.step_data("echo", retcode=1)
        + api.step_data(
            "example cache corrupted; purging.move cache dir to cleanup", retcode=1
        )
        # If an error happens during cache purging, the build summary markdown
        # should still represent the original failure mode, not the purge
        # failure.
        + api.post_process(SummaryMarkdown, "Step('echo') (retcode: 1)")
    )
