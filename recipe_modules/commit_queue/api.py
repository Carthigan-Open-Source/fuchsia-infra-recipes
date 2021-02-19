# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.go.chromium.org.luci.cq.api.config.v2 import cq as config_pb2
from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia.utils import memoize


class CommitQueueApi(recipe_api.RecipeApi):
    """Module for polling parsing commit-queue.cfg."""

    @memoize
    def _load(self, project, config_name=None):
        return self.m.luci_config.commit_queue(project=project, config_name=config_name)

    def all_tryjobs(
        self,
        project=None,
        include_experimental=False,
        include_includable_only=False,
        include_public=True,
        include_private=False,
        config_name=None,
    ):
        cfg = self._load(project, config_name=config_name)

        builders = set()
        if cfg:
            for group in cfg.config_groups:
                for builder in group.verifiers.tryjob.builders:
                    if (
                        not include_public
                        and builder.result_visibility
                        != config_pb2.COMMENT_LEVEL_RESTRICTED
                    ):
                        continue
                    if (
                        not include_private
                        and builder.result_visibility
                        == config_pb2.COMMENT_LEVEL_RESTRICTED
                    ):
                        continue

                    if not include_experimental and builder.experiment_percentage:
                        continue
                    if not include_includable_only and builder.includable_only:
                        continue

                    builders.add(builder.name)

        builders = sorted(builders)
        step = self.m.step("all tryjobs", None)
        step.presentation.logs["tryjobs"] = builders
        return builders
