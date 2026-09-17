# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import re
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    project_config as project_config_pb2,
)
from PB.recipe_modules.fuchsia.validate_lucicfg.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    git_checkout as git_checkout_module,
    validate_lucicfg as validate_lucicfg_module,
)
from RECIPE_MODULES.recipe_engine import (
    luci_config as luci_config_module,
    properties as properties_module,
    raw_io as raw_io_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket_util: buildbucket_util_module.API
    git_checkout: git_checkout_module.API
    luci_config: luci_config_module.API
    properties: properties_module.API
    raw_io: raw_io_module.API
    validate_lucicfg: validate_lucicfg_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    luci_config: luci_config_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    validate_lucicfg: validate_lucicfg_module.TEST_API


INLINE_PROPERTIES_PROTO = """
import "recipe_modules/fuchsia/validate_lucicfg/options.proto";

message InputProperties {
  recipe_modules.fuchsia.validate_lucicfg.Options validate_lucicfg_options = 1;
}
"""

PROPERTIES = InputProperties
_REMOTE = "https://fuchsia.googlesource.com/infra/config"


def RunSteps(api: DEPS, props):
    checkout_root, _ = api.git_checkout(_REMOTE)
    api.validate_lucicfg(checkout_root, props.validate_lucicfg_options)


def GenTests(api: TEST_DEPS):
    def properties(**kwargs):
        return api.properties(
            InputProperties(
                validate_lucicfg_options=api.validate_lucicfg.options(**kwargs)
            )
        )

    nesting = "check for config deployment race conditions"

    yield (
        api.buildbucket_util.test("starlark", git_repo=_REMOTE)
        # Cover the logic for installing lucicfg from a checked-in CIPD ensure
        # file.
        + properties(lucicfg_ensure_file="cipd.ensure")
        # Cover the logic that reads builder names from cr-buildbucket.cfg.
        + api.luci_config.mock_local_config(
            "fuchsia",
            "cr-buildbucket.cfg",
            project_config_pb2.BuildbucketCfg(
                buckets=[
                    dict(
                        name="try",
                        swarming=dict(builders=[dict(name="core.x64-asan")]),
                    )
                ]
            ),
            nesting=nesting,
        )
    )

    # The second file should be validated even if the first one fails.
    yield (
        api.buildbucket_util.test(
            "first_file_invalid", tryjob=True, git_repo=_REMOTE, status="FAILURE"
        )
        + properties(generate_script="config/generate.sh")
        + api.step_data(
            "validate.main.star",
            retcode=1,
            stderr=api.raw_io.output_text(
                'generated files not up-to-date, run `lucicfg generate "dir/file"` to fix'
            ),
        )
        + api.post_process(post_process.MustRun, "validate.dev.star")
        # Make sure we patch in the triggering change, since this is a tryjob.
        + api.post_process(post_process.MustRun, "checkout.git rebase")
    )

    yield (
        api.buildbucket_util.test(
            "cq_new_builder", tryjob=True, git_repo=_REMOTE, status="FAILURE"
        )
        + properties(max_attempts=1)
        + api.luci_config.mock_local_config(
            "fuchsia",
            "commit-queue.cfg",
            api.validate_lucicfg.cq_config(
                [
                    "fuchsia/try/core.x64-asan",
                    "non-fuchsia/try/builder1",
                ]
            ),
            nesting=nesting,
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            re.escape(api.validate_lucicfg.NEW_BUILDERS_IN_CQ_MSG),
        )
    )

    yield (
        api.buildbucket_util.test(
            "deleting_cq_builder", tryjob=True, git_repo=_REMOTE, status="FAILURE"
        )
        + properties(max_attempts=1)
        + api.luci_config.mock_config(
            "fuchsia",
            "commit-queue.cfg",
            api.validate_lucicfg.cq_config(["fuchsia/try/core.x64-asan"]),
            nesting=nesting,
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            re.escape(api.validate_lucicfg.CQ_BUILDERS_DELETED_MSG),
        )
    )

    # It should be considered safe to delete an includable_only builder even if
    # it's still referenced in commit-queue.cfg.
    yield (
        api.buildbucket_util.test(
            "deleting_includable_only_builder", tryjob=True, git_repo=_REMOTE
        )
        + properties()
        + api.luci_config.mock_config(
            "fuchsia",
            "commit-queue.cfg",
            api.validate_lucicfg.cq_config(
                ["fuchsia/try/core.x64-asan"],
                includable_only=True,
            ),
            nesting=nesting,
        )
    )

    yield (
        api.buildbucket_util.test("non_main_branch", tryjob=True)
        + properties()
        + api.buildbucket_util.tryjob_branch("non-main-branch")
        # Race condition check should be skipped on branches other than "main".
        + api.post_process(
            post_process.DoesNotRun, "check for config deployment race conditions"
        )
    )
