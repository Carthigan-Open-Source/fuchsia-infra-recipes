# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from recipe_engine import recipe_test_api

from PB.go.chromium.org.luci.cv.api.config.v2 import config as cv_config_pb2
from PB.recipe_modules.fuchsia.validate_lucicfg.options import Options

NEW_BUILDERS_IN_CQ_MSG = """\
The following builder(s) are referenced in commit-queue.cfg but aren't yet
known to Buildbucket. Create the builder(s) in a separate change before adding
them to commit-queue.cfg.
"""

CQ_BUILDERS_DELETED_MSG = """\
The following builder(s) are running in CQ but missing from
cr-buildbucket.cfg. Remove the builder(s) from CQ in a separate change before
deleting them.
"""


class ValidateLucicfgTestApi(recipe_test_api.RecipeTestApi):
    NEW_BUILDERS_IN_CQ_MSG = NEW_BUILDERS_IN_CQ_MSG
    CQ_BUILDERS_DELETED_MSG = CQ_BUILDERS_DELETED_MSG

    def cq_config(
        self, builders: Iterable[str], includable_only: bool = False
    ) -> cv_config_pb2.Config:
        return cv_config_pb2.Config(
            config_groups=[
                dict(
                    verifiers=dict(
                        tryjob=dict(
                            builders=[
                                dict(name=builder_name, includable_only=includable_only)
                                for builder_name in builders
                            ]
                        )
                    )
                )
            ]
        )

    def options(self, **kwargs: Any) -> Options:
        return Options(
            starlark_paths=["main.star", "dev.star"],
            generated_dir="generated",
            **kwargs,
        )
