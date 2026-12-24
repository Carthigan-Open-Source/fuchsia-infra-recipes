# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from recipe_engine import config_types, recipe_api, recipe_test_api

if TYPE_CHECKING:
    from . import DEPS


class ChangeListUtilApi(recipe_api.RecipeApi):
    """APIs for interacting with presubmit-kitchen-sink."""

    m: DEPS

    def get_postsubmit_tryjobs(
        self,
        change_id: str,
        host: str,
        project: str,
        trigger_all_presubmit: bool,
    ) -> list[str]:
        """Given details of a ChangeList patchset, fetch luci config files and
        return presubmit builds not triggered by CQ but monitored in postsubmit.

        Args:
            change_id             (str)  - https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#change-id
            host                  (str)  - The gerrit review host; do not include `https://`. (e.g. fuchsia-review.googlesource.com)
            project               (str)  - The gerrit project this change is against (e.g. infra/infra)
            trigger_all_presubmit (bool) - Whether to fetch all builders available in presubmit or only fetch builders with `run-postsubmit-tryjobs-include`.

        Returns: seq(string) A list of builder names to be triggered.
        """
        cmd = [
            self._cl_util_tool,
            "run-postsubmit-tryjobs",
            "-gerrit-change-id",
            change_id,
            "-gerrit-host",
            host,
            "-gerrit-project",
            project,
            "-f",
            "-dry-run",
            "-json-output",
            self.m.json.output(),
        ]

        if trigger_all_presubmit:
            cmd.append("-trigger-all-presubmit")

        return self.m.step(
            "fetch required postsubmit builders",
            cmd,
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.json.test_api
            ).output(
                {
                    "builders": [
                        "project/bucket/foo",
                        "project/bucket/bar",
                        "other-project/other-bucket/baz",
                    ]
                }
            ),
            infra_step=True,
        ).json.output["builders"]

    @property
    def _cl_util_tool(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/infra/cl-util/${platform}",
        )
