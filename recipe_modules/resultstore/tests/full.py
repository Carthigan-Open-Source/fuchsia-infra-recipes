# Copyright 2026 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.resultstore.properties import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildproxywrap as buildproxywrap_module,
    resultstore as resultstore_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildproxywrap: buildproxywrap_module.API
    path: path_module.API
    resultstore: resultstore_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    properties: properties_module.TEST_API


def RunSteps(api: DEPS) -> None:
    bpw = api.buildproxywrap.new_instance()
    log_dir = api.path.mkdtemp(prefix="build_logs")
    with api.resultstore(log_dir, bpw.env()):
        api.step("build", ["echo", "Mission accomplished."])


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def resultstore_properties(**kwargs: Any) -> recipe_test_api.TestData:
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
