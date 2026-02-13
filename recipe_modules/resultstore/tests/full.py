# Copyright 2026 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipe_modules.fuchsia.resultstore.properties import InputProperties

DEPS = [
    "fuchsia/buildproxywrap",
    "fuchsia/resultstore",
    "recipe_engine/buildbucket",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]


def RunSteps(api):
    bpw = api.buildproxywrap.new_instance()
    log_dir = api.path.mkdtemp(prefix="build_logs")
    with api.resultstore(log_dir, bpw.env()):
        api.step("build", ["echo", "Mission accomplished."])


def GenTests(api):
    def resultstore_properties(**kwargs):
        kwargs.setdefault(
            "resultstore_instance", "projects/fuchsia-infra/instance/default"
        )
        kwargs.setdefault("cas_instance", "projects/fuchsia-infra/instance/default")
        kwargs.setdefault("project_id", "smooshya")
        kwargs.setdefault("results_url", "http://results-go-here.com")
        props = api.properties(
            **{"$fuchsia/resultstore": InputProperties(**kwargs)}
        ) + api.buildbucket.try_build(project="test", builder="test")
        return props

    yield (api.test("basic") + resultstore_properties())
