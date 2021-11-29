# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Ensure the platform version in fuchsia.git is up-to-date.

The platform version should always be one ahead of the latest milestone branch's
milestone number.
"""

import re

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.release.platform_version_roller import InputProperties

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/build",
    "fuchsia/checkout",
    "fuchsia/gerrit",
    "fuchsia/git",
    "fuchsia/gitiles",
    "fuchsia/release",
    "fuchsia/sso",
    "fuchsia/status_check",
    "recipe_engine/context",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/python",
    "recipe_engine/step",
]

PROPERTIES = InputProperties
COMMIT_MESSAGE = """[roll] Update platform version from {current} to {target}"""


def RunSteps(api, props):
    # This should be a minimal checkout only so that we can read the state of
    # the integration repository's branches.
    integration_dir = api.path.mkdtemp("integration")
    with api.step.nest("checkout integration"):
        api.git.checkout(api.sso.sso_to_https(props.remote), path=integration_dir)

    with api.step.nest("resolve target platform version"), api.context(
        cwd=integration_dir
    ):
        api.git.fetch(all_remotes=True)
        branches = api.release.get_branches(repo_path=integration_dir, remotes=True)
        if not branches:
            return RawResult(
                summary_markdown="%s does not have any release branches" % props.remote,
                status=common_pb2.FAILURE,
            )
        # The target API level is always 1 ahead of the latest milestone
        # branch's milestone number.
        target_platform_version = 1 + (
            max(api.release.get_milestone_from_branch(b) for b in branches)
        )

    with api.step.nest("resolve current platform version"):
        # Use the Gitiles API to resolve the platform version, as this is much
        # faster than doing a full checkout. A full checkout will be performed
        # later if we realize that an update is needed.
        file_content = api.gitiles.fetch(
            "fuchsia.googlesource.com",
            "fuchsia",
            "build/config/fuchsia/platform_version.gni",
        ).decode()

        pattern = re.compile(r"^current_fuchsia_api_level = ([0-9]+)$")
        current_platform_version = None
        for line in file_content.split("\n"):
            result = pattern.search(line)
            if result:
                current_platform_version = int(result.group(1))
                break
        if not current_platform_version:
            return RawResult(
                summary_markdown="current_fuchsia_api_level not found",
                status=common_pb2.FAILURE,
            )

        if current_platform_version == target_platform_version:
            api.python.succeeding_step(
                "nothing to roll",
                "platform version up-to-date",
            )
            return api.auto_roller.nothing_to_roll()

        # If the target platform version isn't equal to or exactly 1 greater
        # than the current platform version, either the current platform version
        # and/or the latest milestone branch are invalid. Raise an exception and
        # do not roll.
        if current_platform_version + 1 != target_platform_version:
            return RawResult(
                summary_markdown="invalid platform versions: target platform "
                "version %d is not an increment of the current platform "
                "version %d" % (target_platform_version, current_platform_version),
                status=common_pb2.INFRA_FAILURE,
            )

    # At this point we've determined that we need to attempt a roll, so perform
    # a full checkout.
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
    )

    with api.step.nest("gen") as presentation:
        # Run GN to get access to tool_paths.json for looking up paths to
        # prebuilt tools.
        gn_results = api.build.gen(
            checkout=checkout,
            fint_params_path=props.fint_params_path,
            presentation=presentation,
        )

    with api.context(cwd=checkout.root_dir):
        api.step(
            "update platform version",
            [
                gn_results.tool("python3"),
                checkout.root_dir.join(
                    "scripts",
                    "versioning",
                    "update_platform_version.py",
                ),
                "--fuchsia-api-level",
                target_platform_version,
            ],
        )

    change = api.auto_roller.attempt_roll(
        api.gerrit.host_from_remote_url(props.remote),
        gerrit_project="fuchsia",
        repo_dir=checkout.root_dir,
        commit_message=COMMIT_MESSAGE.format(
            current=current_platform_version, target=target_platform_version
        ),
        cl_notify_option=props.cl_notify_option,
        create_unique_id=props.create_unique_change_id,
        dry_run=props.dry_run,
    )
    return api.auto_roller.raw_result(change)


def GenTests(api):
    default_props = api.properties(
        project="integration",
        manifest="flower",
        remote="https://fuchsia.googlesource.com/integration",
        fint_params_path="fint_params/platform-version-roller.textproto",
    )
    yield api.status_check.test("no_branches", status="failure") + default_props

    yield api.status_check.test("roll") + api.release.get_branches(
        ["releases/foo", "releases/f1", "releases/f2"],
        nesting="resolve target platform version",
    ) + api.auto_roller.success() + api.gitiles.fetch(
        "resolve current platform version.fetch",
        "Ignore this text\ncurrent_fuchsia_api_level = 2",
    ) + default_props

    yield api.status_check.test("nothing_to_roll") + api.release.get_branches(
        ["releases/foo", "releases/f1"],
        nesting="resolve target platform version",
    ) + api.gitiles.fetch(
        "resolve current platform version.fetch", "current_fuchsia_api_level = 2"
    ) + default_props

    yield api.status_check.test(
        "invalid_platform_version", status="infra_failure"
    ) + api.release.get_branches(
        ["releases/foo", "releases/f1"],
        nesting="resolve target platform version",
    ) + api.gitiles.fetch(
        "resolve current platform version.fetch", "current_fuchsia_api_level = 5"
    ) + default_props

    yield api.status_check.test(
        "current_fuchsia_api_level_not_found", status="failure"
    ) + api.release.get_branches(
        ["releases/foo", "releases/f1"],
        nesting="resolve target platform version",
    ) + api.gitiles.fetch(
        "resolve current platform version.fetch", "invalid api level format"
    ) + default_props
