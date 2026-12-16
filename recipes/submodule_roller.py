# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Update submodules in a Git repository."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.submodule_roller import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    buildbucket_util as buildbucket_util_module,
    gerrit as gerrit_module,
    git as git_module,
    git_checkout as git_checkout_module,
    git_roll_util as git_roll_util_module,
    gitiles as gitiles_module,
    raw_result as raw_result_module,
    roll_commit_message as roll_commit_message_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    context: context_module.API
    gerrit: gerrit_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    git_roll_util: git_roll_util_module.API
    raw_result: raw_result_module.API
    roll_commit_message: roll_commit_message_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    git: git_module.TEST_API
    gitiles: gitiles_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    assert props.submodule_path, "submodule_path is required"

    checkout_dir, _ = api.git_checkout(
        props.remote,
        # No need to actually check out all the submodules, we're just going to
        # update their pinned versions.
        submodules=False,
    )

    with api.context(cwd=checkout_dir):
        api.git.submodule_update(
            paths=[props.submodule_path],
            # We don't initialize submodules during the checkout. `git
            # submodule update` doesn't work on uninitialized submodules, so we
            # have to initialize the submodules that we're rolling.
            init=True,
            # Force the submodule to be cloned even if it has `update = none` in
            # its entry in the .gitmodules file.
            checkout=True,
            # Skip downloading large files to speed up checkouts.
            filters=True,
        )

    with api.context(cwd=checkout_dir):
        submodules = api.git.list_submodules().values()

    # Determine submodule remote url
    submodule_remote = None
    for submodule in submodules:
        if submodule["path"] == props.submodule_path:
            submodule_remote = submodule["url"]
            break
    assert submodule_remote, f"no submodule with path {props.submodule_path!r}"

    new_rev = api.git_roll_util.resolve_new_revision(
        repo=submodule_remote, default_ref=props.default_ref
    )
    assert new_rev, "failed to resolve commit to roll"

    # Determine old revision for given submodule using git submodule status
    with api.context(cwd=checkout_dir):
        submodules = api.git.submodule_status()
        old_rev = None
        for submodule in submodules:
            # Strip any leading special characters or white spaces.
            submodule = submodule.lstrip("+- ")
            if props.submodule_path == submodule.split(" ")[1]:
                old_rev = submodule.split(" ")[0]
                break
        assert old_rev, "failed to resolve old commit"

    if old_rev == new_rev:
        api.step.empty("nothing to roll", step_text="detected noop roll")
        return api.auto_roller.nothing_to_roll()

    with api.context(cwd=checkout_dir / props.submodule_path):
        api.git.fetch("origin", refspec=new_rev)
        api.git.raw_checkout(ref="FETCH_HEAD")

    gerrit_host = api.gerrit.host_from_remote_url(props.remote)

    roll = api.git_roll_util.get_roll(
        repo_url=submodule_remote,
        repo_short_name=props.submodule_path,
        old_rev=old_rev,
        new_rev=new_rev,
        gerrit_host=gerrit_host,
    )
    author_override = api.git_roll_util.get_author_override(roll)
    commit_message = api.roll_commit_message.format(
        roll,
        send_comment=props.send_comment,
    )

    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=checkout_dir,
        commit_message=commit_message,
        author_override=author_override,
    )
    return api.auto_roller.raw_result(change)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        props = {
            "submodule_path": "foo/bar",
            "remote": "https://fuchsia.googlesource.com/integration",
            "default_ref": "refs/heads/main",
            "roll_options": {
                "remote": "https://fuchsia.googlesource.com/integration",
            },
        }
        props.update(kwargs)
        return api.properties(InputProperties(**props))

    yield (
        api.buildbucket_util.test("roll", builder="submodule-roller")
        + api.git.list_submodules(
            "list submodules",
            "\n".join(
                [
                    "submodule.foo/bar.url=https://fuchsia.googlesource.com/foo/bar",
                    "submodule.foo/bar.path=foo/bar",
                ]
            ),
        )
        + api.git.submodule_status(
            "git submodule status",
            "2d214e84bbfdc9338ead4790ae15145d013976fa foo/bar (remotes/origin/head)",
        )
        + api.gitiles.log("log foo/bar", "A")
        + api.auto_roller.success()
        + properties()
    )

    yield (
        api.buildbucket_util.test("noop_roll", builder="submodule-roller")
        + api.git.list_submodules(
            "list submodules",
            "\n".join(
                [
                    "submodule.foo/bar.url=https://fuchsia.googlesource.com/foo/bar",
                    "submodule.foo/bar.path=foo/bar",
                ]
            ),
        )
        + api.git.get_remote_branch_head(
            "git ls-remote", "2d214e84bbfdc9338ead4790ae15145d013976fa"
        )
        + api.git.submodule_status(
            "git submodule status",
            "2d214e84bbfdc9338ead4790ae15145d013976fa foo/bar (remotes/origin/head)",
        )
        + properties()
    )
