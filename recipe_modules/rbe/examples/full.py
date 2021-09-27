# Copyright 2021 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.recipe_modules.fuchsia.rbe.properties import InputProperties

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/rbe",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]


def RunSteps(api):
    api.rbe.set_path(api.path["cleanup"].join("rbe"))
    with api.rbe():
        # build something using rbe.
        api.step("build", ["echo", "Mission Complete!"])

    api.rbe.set_config_path(api.path["cleanup"].join("configs"))
    with api.rbe():
        # build something using rbe.
        api.step("build", ["echo", "Misison Accomplished!"])


def GenTests(api):
    def rbe_properties(**kwargs):
        kwargs.setdefault("instance", "projects/fuchsia-infra/instance/default")
        props = api.properties(
            **{"$fuchsia/rbe": InputProperties(**kwargs)}
        ) + api.buildbucket.try_build(project="test", builder="test")
        return props

    yield (api.status_check.test("basic") + rbe_properties())

    yield (
        api.status_check.test("start_rbe_failed", status="infra_failure")
        + api.step_data("setup remote execution.start reproxy", retcode=1)
    )

    yield (
        api.status_check.test("stop_rbe_failed", status="infra_failure")
        + api.step_data("teardown remote execution.stop reproxy", retcode=1)
    )
