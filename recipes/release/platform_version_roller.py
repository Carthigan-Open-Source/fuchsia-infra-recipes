# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Ensure the platform version in fuchsia.git is up-to-date.

The platform version should always be one ahead of the latest milestone branch's
milestone number.
"""

import json

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.release.platform_version_roller import InputProperties

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/build",
    "fuchsia/checkout",
    "fuchsia/git",
    "fuchsia/git_checkout",
    "fuchsia/gitiles",
    "fuchsia/release",
    "fuchsia/sso",
    "recipe_engine/context",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = InputProperties
BUMP_COMMIT_MESSAGE = """[roll] Update platform version from {current} to {target}"""
FREEZE_COMMIT_MESSAGE = """[roll] Freeze platform version {current}"""


def RunSteps(api, props):
    # This should be a minimal checkout only so that we can read the state of
    # the integration repository's branches.
    with api.step.nest("checkout integration"):
        integration_dir, _ = api.git_checkout(api.sso.sso_to_https(props.remote))

    current_platform_version = None
    with api.step.nest("resolve current platform version"):
        # Use the Gitiles API to resolve the platform version, as this is much
        # faster than doing a full checkout. A full checkout will be performed
        # later if we realize that an update is needed.
        file_content = api.gitiles.fetch(
            "fuchsia.googlesource.com",
            "fuchsia",
            "sdk/version_history.json",
        ).decode()
        api_levels = json.loads(file_content)["data"]["api_levels"]
        for version, info in api_levels.items():
            if info["status"] == "in-development":
                current_platform_version = int(version)
                break

    assert current_platform_version

    if not props.is_freeze:
        # If running the recipe in dry_run mode, artificially bump the target platform
        # version for testing purposes. The CL won't be submitted.
        if props.roll_options.dry_run:
            with api.step.nest("manually set target platform revision for dry-run"):
                target_platform_version = current_platform_version + 1
        else:
            with api.step.nest("resolve target platform version"), api.context(
                cwd=integration_dir
            ):
                target_platform_version = resolve_target_platform_version(
                    api, props, integration_dir
                )
                if target_platform_version is None:
                    return RawResult(
                        summary_markdown=f"{props.remote} does not have any release branches",
                        status=common_pb2.FAILURE,
                    )

            if current_platform_version == target_platform_version:
                api.step.empty(
                    "nothing to roll", step_text="platform version up-to-date"
                )
                return api.auto_roller.nothing_to_roll()

            # If the target platform version isn't equal to or exactly 1 greater
            # than the current platform version, either the current platform version
            # and/or the latest milestone branch are invalid. Raise an exception and
            # do not roll.
            if current_platform_version + 1 != target_platform_version:
                return RawResult(
                    summary_markdown=f"invalid platform versions: target platform version {target_platform_version} is not an increment of the current platform version {current_platform_version}",
                    status=common_pb2.INFRA_FAILURE,
                )

    # At this point we've determined that we need to attempt a roll, so perform
    # a full checkout.
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
    )

    # Build Fuchsia to generate the golden files for API level N.
    # The build is expected to modify source files that are themselves build inputs,
    # so a subsequent build attempt is not expected to be clean.
    api.build.with_options(
        checkout=checkout,
        fint_params_path=props.fint_params_path,
        allow_dirty=True,
        clean_check=False,
    )

    if props.is_freeze:
        commit_message = FREEZE_COMMIT_MESSAGE.format(current=current_platform_version)
    else:
        commit_message = BUMP_COMMIT_MESSAGE.format(
            current=current_platform_version, target=target_platform_version
        )

    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=checkout.root_dir,
        commit_message=commit_message,
    )
    return api.auto_roller.raw_result(change)


def resolve_target_platform_version(api, props, integration_dir):
    api.git.fetch(all_remotes=True)
    branches = api.release.get_branches(repo_path=integration_dir, remotes=True)

    if not branches:
        return None

    # The target API level is always 1 ahead of the latest milestone
    # branch's milestone number.
    target_platform_version = 1 + max(
        api.release.get_milestone_from_branch(b, props.branch_prefix) for b in branches
    )

    return target_platform_version


def GenTests(api):
    def properties(**kwargs):
        """Sample values of the roller's properties."""
        props = {
            "project": "integration",
            "manifest": "flower",
            "remote": "https://fuchsia.googlesource.com/integration",
            "branch_prefix": "f",
            "fint_params_path": "fint_params/platform-version-roller.textproto",
            "roll_options": {
                "remote": "sso://turquoise-internal/integration",
            },
        }
        props.update(**kwargs)
        return api.properties(**props)

    yield (
        api.test("no_branches", status="FAILURE")
        + api.gitiles.fetch(
            "resolve current platform version.fetch",
            b"""
    {
        "data": {
            "name": "Platform version map",
            "type": "version_history",
            "api_levels": {
                "2": {
                    "abi_revision": "0x099D5AB9C26B64DA",
                    "status": "in-development"
                }
            }
        },
        "schema_id": "https://fuchsia.dev/schema/version_history-22rnd667.json"
    }
            """,
        )
        + properties()
    )

    yield (
        api.test("roll")
        + api.release.get_branches(
            ["releases/foo", "releases/f1", "releases/f2"],
            nesting="resolve target platform version",
        )
        + api.auto_roller.success()
        + api.gitiles.fetch(
            "resolve current platform version.fetch",
            b"""
    {
        "data": {
            "name": "Platform version map",
            "type": "version_history",
            "api_levels": {
                "2": {
                    "abi_revision": "0x099D5AB9C26B64DA",
                    "status": "in-development"
                }
            }
        },
        "schema_id": "https://fuchsia.dev/schema/version_history-22rnd667.json"
    }
            """,
        )
        + properties()
    )

    yield (
        api.test("freeze")
        + api.auto_roller.success()
        + api.gitiles.fetch(
            "resolve current platform version.fetch",
            b"""
    {
        "data": {
            "name": "Platform version map",
            "type": "version_history",
            "api_levels": {
                "2": {
                    "abi_revision": "0x099D5AB9C26B64DA",
                    "status": "in-development"
                }
            }
        },
        "schema_id": "https://fuchsia.dev/schema/version_history-22rnd667.json"
    }
            """,
        )
        + properties(is_freeze=True)
    )

    yield (
        api.test("nothing_to_roll")
        + api.release.get_branches(
            ["releases/foo", "releases/f1"],
            nesting="resolve target platform version",
        )
        + api.gitiles.fetch(
            "resolve current platform version.fetch",
            b"""
    {
        "data": {
            "name": "Platform version map",
            "type": "version_history",
            "api_levels": {
                "2": {
                    "abi_revision": "0x099D5AB9C26B64DA",
                    "status": "in-development"
                }
            }
        },
        "schema_id": "https://fuchsia.dev/schema/version_history-22rnd667.json"
    }
            """,
        )
        + properties()
    )

    yield (
        api.test("invalid_platform_version", status="INFRA_FAILURE")
        + api.release.get_branches(
            ["releases/foo", "releases/f1"],
            nesting="resolve target platform version",
        )
        + api.gitiles.fetch(
            "resolve current platform version.fetch",
            b"""
    {
        "data": {
            "name": "Platform version map",
            "type": "version_history",
            "api_levels": {
                "5": {
                    "abi_revision": "0x099D5AB9C26B64DA",
                    "status": "in-development"
                }
            }
        },
        "schema_id": "https://fuchsia.dev/schema/version_history-22rnd667.json"
    }
            """,
        )
        + properties()
    )

    yield (
        api.test("dry_run")
        + properties(roll_options={"dry_run": True})
        + api.gitiles.fetch(
            "resolve current platform version.fetch",
            b"""
    {
        "data": {
            "name": "Platform version map",
            "type": "version_history",
            "api_levels": {
                "2": {
                    "abi_revision": "0x099D5AB9C26B64DA",
                    "status": "in-development"
                }
            }
        },
        "schema_id": "https://fuchsia.dev/schema/version_history-22rnd667.json"
    }
            """,
        )
        + api.auto_roller.dry_run_success()
    )
