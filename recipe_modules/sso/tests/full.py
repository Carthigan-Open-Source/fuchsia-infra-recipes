# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.sso.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import sso as sso_module
from RECIPE_MODULES.recipe_engine import (
    defer as defer_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    defer: defer_module.API
    sso: sso_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API
    sso: sso_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
    // Extra hosts are separate from hosts because hosts gets processed during
    // initialize() which can't fail in tests.
    repeated string extra_hosts = 1;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    with api.step.nest("steps"):
        api.sso.initialize()
        api.sso.configure_insteadof("fuchsia")
        api.sso.configure_insteadof("sso://purple")

        # Converted to "https://fuchsia.googlesource.com/fuchsia.git".
        sso_to_https(api, "sso://fuchsia/fuchsia.git")
        sso_to_https(api, "sso://fuchsia.googlesource.com/fuchsia.git")
        sso_to_https(api, "sso://fuchsia.git.corp.google.com/fuchsia.git")
        sso_to_https(api, "https://fuchsia.git.corp.google.com/fuchsia.git")

        # Not an "sso://" or ".git.corp.google.com" URL, unchanged.
        sso_to_https(api, "https://fuchsia/fuchsia")

        with api.defer.context() as defer:
            for host in props.extra_hosts:
                defer(api.sso.configure_insteadof, host)


def sso_to_https(api: DEPS, sso: str) -> None:
    with api.step.nest("sso to https") as pres:
        pres.logs["sso"] = sso
        pres.logs["https"] = api.sso.sso_to_https(sso)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def props(*args: Any, **kwargs: Any) -> recipe_test_api.TestData:
        extra_hosts = kwargs.pop("extra_hosts", [])
        return api.properties(
            InputProperties(extra_hosts=extra_hosts)
        ) + api.properties(
            **{"$fuchsia/sso": api.sso.properties(*args, **kwargs)["$fuchsia/sso"]}
        )

    yield api.test("basic") + props()

    yield (
        api.test("multiple")
        + props(
            hosts=[
                "fuchsia",
                "fuchsia.googlesource.com",
                "fuchsia.git.corp.google.com",
            ],
        )
    )

    yield (
        api.test("bad", status="FAILURE")
        + props(extra_hosts=[".fuchsia", "fuchsia.", "fuch_sia"])
        + props(extra_hosts=[".fuchsia", "fuchsia.", "fuch_sia", "fuch-sia"])
    )
