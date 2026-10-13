# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""
Runs static analysis checks defined in shac.star in an arbitrary repository.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_api, recipe_test_api

from PB.go.fuchsia.dev.shac_project.shac.internal.sarif import sarif as sarif_pb2
from PB.recipes.fuchsia.shac import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cipd_ensure as cipd_ensure_module,
    git_checkout as git_checkout_module,
    raw_result as raw_result_module,
    shac as shac_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    defer as defer_module,
    json as json_module,
    properties as properties_module,
    proto as proto_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd_ensure: cipd_ensure_module.API
    context: context_module.API
    defer: defer_module.API
    git_checkout: git_checkout_module.API
    raw_result: raw_result_module.API
    shac: shac_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API
    proto: proto_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout_dir, _ = api.git_checkout(repo=props.remote)
    if props.bootstrap_step:
        with api.context(cwd=checkout_dir):
            api.step(
                props.bootstrap_step,
                [checkout_dir / props.bootstrap_step],
            )

    if props.shac_path:
        shac_path = checkout_dir / props.shac_path
    else:
        shac_path = api.cipd_ensure(
            api.resource("cipd.ensure"),
            "fuchsia/shac/${platform}",
        )

    # Defer results so a failure in one of `shac check` and `shac test` doesn't
    # hide failures in the other.
    with api.defer.context() as defer:
        defer(
            api.shac.check,
            root=checkout_dir,
            shac_path=shac_path,
            entrypoint=props.entrypoint,
        )
        if props.run_tests:
            defer(api.shac.test, root=checkout_dir, shac_path=shac_path)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        return api.properties(remote="https://foo.googlesource.com/bar", **kwargs)

    yield api.buildbucket_util.test("basic") + properties()

    yield api.buildbucket_util.test("shac_path") + properties(
        bootstrap_step="scripts/bootstrap.sh",
        shac_path="tools/shac",
    )

    yield api.buildbucket_util.test("run_tests") + properties(run_tests=True)

    yield (
        api.buildbucket_util.test("run_tests_both_fail", status="FAILURE")
        + properties(run_tests=True)
        + api.step_data(
            "shac check",
            api.proto.output(
                sarif_pb2.Document(
                    runs=[
                        sarif_pb2.Run(
                            tool=sarif_pb2.Tool(
                                driver=sarif_pb2.ToolComponent(name="some_check")
                            ),
                            results=[
                                sarif_pb2.Result(
                                    level="error",
                                    message=sarif_pb2.Message(text="bad thing"),
                                )
                            ],
                        )
                    ]
                )
            ),
            retcode=1,
        )
        + api.step_data(
            "shac test",
            api.json.output(
                [
                    {
                        "name": "test_foo",
                        "file": "foo_test.star",
                        "status": "FAIL",
                        "error": "assertion failed",
                    }
                ]
            ),
            retcode=1,
        )
    )
