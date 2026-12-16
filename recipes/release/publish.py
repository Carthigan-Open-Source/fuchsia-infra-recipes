# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Publish one or more releases to channels."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from operator import xor

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.release.publish import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    git as git_module,
    git_checkout as git_checkout_module,
    lkg as lkg_module,
    publish as publish_module,
    raw_result as raw_result_module,
    release as release_module,
    sso as sso_module,
    utils as utils_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.fuchsia.utils import pluralize
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    json as json_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket_util: buildbucket_util_module.API
    context: context_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    lkg: lkg_module.API
    publish: publish_module.API
    raw_io: raw_io_module.API
    raw_result: raw_result_module.API
    release: release_module.API
    sso: sso_module.API
    step: step_module.API
    utils: utils_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    json: json_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    release: release_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> RawResult | None:
    with api.step.nest("check inputs"):
        if not (
            xor(bool(props.lkg_builders), bool(props.release_version))
            or xor(bool(props.release_version), bool(props.target_branch))
        ):
            api.step.empty(
                "invalid version input",
                step_text=(
                    "must specify exactly one of `lkg_builders`, "
                    "`release_version`, or `target_branch`"
                ),
                status=api.step.FAILURE,
            )
        if (props.lkg_builders or props.target_branch) and not props.remote:
            api.step.empty(
                "missing remote input",
                step_text=(
                    "`remote` must be specified if `lkg_builders` or `target_branch` is"
                ),
                status=api.step.FAILURE,
            )
        if props.target_branch and not api.release.validate_branch(props.target_branch):
            api.step.empty(
                "invalid target branch input",
                step_text='`target_branch` must start with "releases/"',
                status=api.step.FAILURE,
            )
        if props.release_version:
            try:
                api.release.ReleaseVersion.from_string(props.release_version)
            except AssertionError as e:
                raise api.step.StepFailure(str(e))

    with api.step.nest("resolve checkout ref"):
        checkout_ref = resolve_checkout_ref(
            api,
            props.lkg_builders,
            props.target_branch,
            props.release_version,
        )

    https_remote = api.sso.sso_to_https(props.remote)

    checkout_dir, revision = api.git_checkout(
        https_remote, revision=checkout_ref, cache=False
    )

    with api.step.nest("resolve release version"), api.context(cwd=checkout_dir):
        # If we're computing a revision from LKG builders, compute a synthetic
        # release version based on revision count (HEAD should be pointing to
        # the LKG at this point). There is no use-case yet for resolving an LKG
        # revision to a release version based on git tags.
        if props.lkg_builders:
            # TODO(fxbug.dev/89996): The synthetic release version is
            # conventionally computed from rev_list_count. Move this to
            # release/api.py so it can be properly shared with run_script.py.
            release_version = api.release.ReleaseVersion(
                major=0,
                # ReleaseVersion enforces that the `date` passed to the
                # constructor is 8 digits. As a hack to pass a date of 0, we
                # pass a "valid" date here and then zero it by overriding the
                # field afterward.
                date=11111111,
                release=0,
                candidate=api.git.rev_list_count("HEAD"),
            )
            # TODO: provide a legit mechanism for creating a ReleaseVersion with
            # a date of zero.
            release_version.date = 0
        elif props.release_version:
            release_version = api.release.ReleaseVersion.from_string(
                props.release_version
            )
        else:
            release_version = api.release.ref_to_release_version(revision, checkout_dir)
            if not release_version:
                api.step.empty(
                    "invalid target branch state",
                    step_text="`target_branch` HEAD is not a release version",
                    status=api.step.FAILURE,
                )

    successful_channels = []
    unsuccessful_channels = []
    error_logs = []
    step_msg = "stop rollout" if props.stop_rollout else "propose release"
    build_type_msg = "non GI" if props.no_gi_build else "GI"
    for channel_info in props.channels:
        step_name = f"{step_msg} for {channel_info.product_shortname} {build_type_msg} build {release_version} to {channel_info.channel}"
        step = api.publish.release(
            step_name,
            channel_info.product_shortname,
            release_version,
            channel_info.channel,
            publish_host=props.publish_host,
            rollout_pct=props.rollout_pct,
            no_gi_build=props.no_gi_build,
            urgent_update=props.urgent_update,
            stop_rollout=props.stop_rollout,
            switch_channel=channel_info.switch_channel,
            ok_ret="any",
            stderr=api.raw_io.output_text(),
        )
        if step.retcode:
            step.presentation.status = api.step.FAILURE
            unsuccessful_channels.append(channel_info)
            step.presentation.logs["stderr"] = step.stderr
            error_logs.append(step.stderr)
        else:
            step.presentation.links["proposal"] = step.json.output["proposal"]
            if not props.stop_rollout:
                successful_channels.append(channel_info)

    if unsuccessful_channels:
        summary_title = f"failed to {step_msg} for {pluralize('channel', len(unsuccessful_channels))}, see debug logs:"
        return RawResult(
            summary_markdown=api.buildbucket_util.summary_message(
                raw_text="\n\n".join([summary_title] + error_logs),
                truncation_message="see `propose release` stderrs for full failure details",
            ),
            status=common_pb2.FAILURE,
        )


def resolve_checkout_ref(
    api: DEPS, lkg_builders: Iterable[str], target_branch: str, release_version: str
) -> str:
    if lkg_builders:
        return api.lkg.revision(
            step_name="get last-known-good revision",
            builders=lkg_builders,
            test_data="lkgrevision",
        )
    return target_branch or f"refs/tags/releases/{release_version}"


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("invalid_version_input", status="FAILURE")
        + api.properties(
            InputProperties(
                channels=[{"product_shortname": "product", "channel": "channel"}],
            )
        )
    )
    yield (
        api.test("missing_remote_input", status="FAILURE")
        + api.properties(
            InputProperties(
                channels=[{"product_shortname": "product", "channel": "channel"}],
                target_branch="releases/branch",
            )
        )
    )
    yield (
        api.test("invalid_target_branch", status="FAILURE")
        + api.properties(
            InputProperties(
                channels=[{"product_shortname": "product", "channel": "channel"}],
                target_branch="invalid_branch",
                remote="sso://fuchsia/integration",
            )
        )
    )
    yield (
        api.test("invalid_target_branch_state", status="FAILURE")
        + api.properties(
            InputProperties(
                channels=[{"product_shortname": "product", "channel": "channel"}],
                target_branch="releases/branch",
                remote="sso://fuchsia/integration",
            )
        )
        + api.release.ref_to_release_version(
            "",
            nesting="resolve release version",
            retcode=1,
        )
    )
    yield (
        api.test("invalid_target_version", status="FAILURE")
        + api.properties(
            InputProperties(
                release_version="1.0.0",
                remote="sso://fuchsia/integration",
            )
        )
    )
    yield (
        api.test("publish_from_target_branch")
        + api.properties(
            InputProperties(
                channels=[{"product_shortname": "product", "channel": "channel"}],
                rollout_pct=100,
                target_branch="releases/branch",
                remote="sso://fuchsia/integration",
            )
        )
        + api.release.ref_to_release_version(
            "releases/1.20210101.0.1",
            nesting="resolve release version",
        )
        + api.step_data(
            "propose release for product GI build 1.20210101.0.1 to channel",
            api.json.output({"proposal": "http://releases/proposal"}),
        )
    )
    yield (
        api.test("publish_from_lkg")
        + api.properties(
            InputProperties(
                channels=[
                    {
                        "product_shortname": "product",
                        "channel": "channel",
                    }
                ],
                lkg_builders=["project/bucket/builder"],
                remote="sso://fuchsia/integration",
            )
        )
        + api.step_data(
            "resolve release version.git rev-list --count",
            api.raw_io.stream_output_text("1"),
        )
        + api.step_data(
            "propose release for product GI build 0.0.0.1 to channel",
            api.json.output({"proposal": "http://releases/proposal"}),
        )
    )
    yield (
        api.test("publish_from_release_version")
        + api.properties(
            InputProperties(
                channels=[
                    {
                        "product_shortname": "product",
                        "channel": "channel",
                        "switch_channel": "switch-channel",
                    }
                ],
                release_version="1.20210101.0.1",
                publish_host="publish.googleapis.com",
                urgent_update=True,
            )
        )
        + api.step_data(
            "propose release for product GI build 1.20210101.0.1 to channel",
            api.json.output({"proposal": "http://releases/proposal"}),
        )
    )
    yield (
        api.test("stop_rollout")
        + api.properties(
            InputProperties(
                channels=[{"product_shortname": "product", "channel": "channel"}],
                release_version="1.20210101.0.1",
                publish_host="publish.googleapis.com",
                stop_rollout=True,
            )
        )
        + api.step_data(
            "stop rollout for product GI build 1.20210101.0.1 to channel",
            api.json.output({"proposal": "http://releases/proposal"}),
        )
    )
    yield (
        api.test("non_gi_build")
        + api.properties(
            InputProperties(
                channels=[{"product_shortname": "product", "channel": "channel"}],
                release_version="1.20210101.0.1",
                publish_host="publish.googleapis.com",
                no_gi_build=True,
            )
        )
        + api.step_data(
            "propose release for product non GI build 1.20210101.0.1 to channel",
            api.json.output({"proposal": "http://releases/proposal"}),
        )
    )
    yield (
        api.test("failed_publish", status="FAILURE")
        + api.properties(
            InputProperties(
                channels=[
                    {"product_shortname": "product", "channel": "old-channel"},
                    {"product_shortname": "product", "channel": "new-channel"},
                ],
                release_version="1.20210101.0.1",
            )
        )
        + api.step_data(
            "propose release for product GI build 1.20210101.0.1 to old-channel",
            stderr=api.raw_io.output_text("old-channel not found"),
            retcode=1,
        )
        + api.step_data(
            "propose release for product GI build 1.20210101.0.1 to new-channel",
            api.json.output({"proposal": "http://releases/proposal"}),
        )
    )
