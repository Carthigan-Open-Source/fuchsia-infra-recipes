# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Test API for bisector."""

from __future__ import annotations

from collections.abc import Sequence

from recipe_engine import recipe_test_api

from PB.recipe_modules.fuchsia.bisector.options import Options


class BisectorTestApi(recipe_test_api.RecipeTestApi):
    """Test API for bisector."""

    def options(
        self,
        *,
        included_buckets: Sequence[str] = (),
        excluded_buckets: Sequence[str] = (),
        dry_run: bool = False,
        max_triggered_builds: int = 0,
        consoles=(),
    ):
        opts = Options(
            dry_run=dry_run,
            max_triggered_builds=max_triggered_builds,
        )
        opts.included_buckets.extend(included_buckets)
        opts.excluded_buckets.extend(excluded_buckets)
        opts.consoles.extend(consoles)
        return opts

    def commit40(self, n: int) -> str:
        assert isinstance(n, int)
        return ("c" + f"{n:06d}" * 7)[0:40]
