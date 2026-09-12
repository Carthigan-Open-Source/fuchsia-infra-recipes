# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime

from recipe_engine import recipe_test_api

from PB.recipe_modules.fuchsia.gerrit_auto_submit import options as gas_options


def _step_name_prefix(host, iteration):
    parts = []
    if iteration is not None:
        parts.append(str(iteration))
    if host:
        parts.append(host)
    return "".join(part + "." for part in parts)


class GerritAutoSubmitTestApi(recipe_test_api.RecipeTestApi):
    DEFAULT_UPDATED_DATETIME = datetime.datetime(2024, 1, 1, 13, 14, 15)
    FORMAT = "%Y-%m-%d %H:%M:%S.%f000"

    def host_config(self, **kwargs):
        return gas_options.HostConfig(**kwargs)

    def options(self, *host_configs, max_attempts=4, **kwargs):
        if not host_configs:
            host_configs = [self.host_config()]

        opts = gas_options.Options(
            host_configs=host_configs,
            max_attempts=max_attempts,
            **kwargs,
        )

        return self.m.properties(**{"gerrit_auto_submit_options": opts})

    def cq_success(self, gerrit_host=None, iteration=None, change_num=3965):
        return self.step_data(
            f"{_step_name_prefix(gerrit_host, iteration)}cq.{change_num}.set CQ+2",
            self.m.json.output({}),
            retcode=0,
        )

    def changes_query_test_data(
        self,
        gerrit_host=None,
        iteration=None,
        change_num=3965,
        revision="27cc4558b5a3d3387dd11ee2df7a117e7e581822",
    ):
        return self.step_data(
            f"{_step_name_prefix(gerrit_host, iteration)}get eligible.get changes",
            self.m.json.output(
                [
                    {
                        "id": "myProject~main~I8473b95934b5732ac55d26311a706c9c2bde9939",
                        "project": "myProject",
                        "branch": "main",
                        "change_id": "I8473b95934b5732ac55d26311a706c9c2bde9939",
                        "subject": 'Revert "Implementing Feature X"',
                        "status": "NEW",
                        "created": "2013-02-01 09:59:32.126000000",
                        "updated": "2013-02-21 11:16:36.775000000",
                        "_number": change_num,
                        "owner": {"name": "John Doe"},
                        "current_revision": revision,
                        "labels": {
                            "Fuchsia-Auto-Submit": {"approved": {"_account_id": 125215}}
                        },
                    }
                ]
            ),
        )

    def changes_submitted_together_test_data(
        self, other_change_count=0, gerrit_host=None, iteration=None, change_num=3965
    ):
        return self.step_data(
            f"{_step_name_prefix(gerrit_host, iteration)}get eligible.get details for {change_num}.find dependent changes",
            self.m.json.output(
                {
                    "changes": [
                        {
                            "id": "myProject~main~I8473b95934b5732ac55d26311a706c9c2bde994%d"
                            % n,
                        }
                        for n in range(other_change_count)
                    ],
                    "non_visible_changes": other_change_count,
                }
            ),
        )

    def mergeable_test_data(
        self,
        mergeable=True,
        retcode=0,
        gerrit_host=None,
        iteration=None,
        change_num=3965,
    ):
        return self.step_data(
            f"{_step_name_prefix(gerrit_host, iteration)}cq.{change_num}.get mergeable",
            self.m.json.output({"mergeable": mergeable}),
            retcode=retcode,
        )

    def rebase_test_data(
        self, success=True, gerrit_host=None, iteration=None, change_num=3965
    ):
        return self.step_data(
            f"{_step_name_prefix(gerrit_host, iteration)}cq.{change_num}.rebase",
            retcode=0 if success else 1,
        )
