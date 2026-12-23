# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""A recipe for integration-testing the recipe_wrapper tool.

The recipe executes the following steps:
1. Checks out the repo containing the recipe_wrapper tool.
2. Builds recipe_wrapper.
3. Invokes recipe_wrapper locally, instructing it to run the child.py
   recipe, which makes some assertions about the way that recipe_wrapper
   invoked it.
4. If the subbuild fails, exit with the same status (failure or infra failure).
5. In case of success, makes assertions about the resulting build.proto
   emitted by recipe_wrapper.

This differs a bit from how recipe_wrapper will be run in production,
because here recipe_wrapper is invoked by recipe engine code whereas in
production recipe_wrapper is invoked as the top-level luciexe by bbagent
itself, and the two invoke luciexe executables slightly differently (most
notably, the recipe engine sets the --output flag).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, cast

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.recipe_wrapper_test.parent import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    git_checkout as git_checkout_module,
    go as go_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    path as path_module,
    properties as properties_module,
    proto as proto_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    context: context_module.API
    git_checkout: git_checkout_module.API
    go: go_module.API
    path: path_module.API
    proto: proto_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API
    step: step_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> RawResult | None:
    checkout_dir, _ = api.git_checkout(props.repo)

    recipe_wrapper = api.path.mkdtemp("build") / "recipe_wrapper"
    with api.context(cwd=checkout_dir):
        api.go.build(["-o", recipe_wrapper, props.go_package])

    subbuild = build_pb2.Build(
        builder=dict(
            builder=props.child_builder,
            bucket=api.buildbucket.build.builder.bucket,
            project=api.buildbucket.build.builder.project,
        )
    )
    subbuild.input.properties["recipe_wrapper_enabled"] = True

    # Log the input build.proto for debugging purposes.
    step = api.step.empty("construct child build.proto")
    step.presentation.logs["child build.proto"] = api.proto.encode(
        subbuild, api.proto.JSONPB, indent=2
    ).splitlines()

    try:
        subbuild = api.step.sub_build(
            "recipe_wrapper",
            [recipe_wrapper],
            subbuild,
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, api.step.test_api
            ).sub_build(
                mock_output_build(output_properties={"output_property": "foo"})
            ),
        ).step.sub_build
    except api.step.InfraFailure as e:
        subbuild = api.step.active_result.step.sub_build
        # If the child build completed with an infra failure status, then there
        # was probably a true infra failure within the subbuild (e.g. checkout
        # failure due to a Git server outage).
        if subbuild and subbuild.status == common_pb2.INFRA_FAILURE:
            summary = "child build had infra failure"
            if subbuild.summary_markdown:
                summary = f"{summary}: {subbuild.summary_markdown}"
            raise api.step.InfraFailure(summary)
        # If no child build was retrieved, or if the child build *didn't* have
        # an infra failure but processing the child build produced an infra
        # failure, then the version of recipe_wrapper that we're testing is
        # probably buggy.
        assert e.retcode is not None
        raise api.step.StepFailure(
            f"recipe_wrapper failed to produce a valid output build.proto (retcode {int(e.retcode)})"
        )

    # Validate that recipe_wrapper forwarded any output properties set by the
    # child recipe.
    if "output_property" not in subbuild.output.properties:
        return RawResult(
            summary_markdown="checks failed: recipe_wrapper didn't forward "
            "output properties from the subbuild",
            status=common_pb2.FAILURE,
        )


def mock_output_build(
    status: common_pb2.Status = common_pb2.SUCCESS,
    output_properties: Mapping[str, Any] | None = None,
    **kwargs: Any,
) -> build_pb2.Build:
    build = build_pb2.Build(status=status, **kwargs)
    build.output.properties.update(output_properties or {})
    return build


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties() -> recipe_test_api.TestData:
        return api.properties(
            InputProperties(
                repo="https://host.googlesource.com/infra",
                child_builder="child-builder",
            )
        )

    yield api.buildbucket_util.test("basic", tryjob=True) + properties()

    yield (
        api.buildbucket_util.test("subbuild_fails", tryjob=True, status="FAILURE")
        + properties()
        + api.step_data(
            "recipe_wrapper",
            api.step.sub_build(mock_output_build(status=common_pb2.FAILURE)),
        )
    )

    yield (
        api.buildbucket_util.test(
            "subbuild_infra_fails", tryjob=True, status="INFRA_FAILURE"
        )
        + properties()
        + api.step_data(
            "recipe_wrapper",
            api.step.sub_build(
                mock_output_build(
                    status=common_pb2.INFRA_FAILURE, summary_markdown="checkout failed"
                )
            ),
        )
    )

    yield (
        api.buildbucket_util.test(
            "missing_output_property", tryjob=True, status="FAILURE"
        )
        + properties()
        + api.step_data(
            "recipe_wrapper",
            api.step.sub_build(mock_output_build(output_properties={})),
        )
    )

    yield (
        api.buildbucket_util.test(
            "recipe_wrapper_broken", tryjob=True, status="FAILURE"
        )
        + properties()
        # The retcode of a luciexe is ignored, what causes an exception is when
        # the luciexe doesn't produce an output build (or the output build is
        # malformed).
        + api.step_data("recipe_wrapper", api.step.sub_build(None), retcode=2)
    )
