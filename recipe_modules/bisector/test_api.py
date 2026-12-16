# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Test API for bisector."""

from __future__ import annotations

from collections.abc import Sequence

from recipe_engine import recipe_test_api

from PB.recipe_modules.fuchsia.bisector.options import Options
from PB.recipe_modules.fuchsia.bisector.properties import Commit, InputProperties


class BisectorTestApi(recipe_test_api.RecipeTestApi):
    """Test API for bisector."""

    def in_bisection(
        self,
        value: bool = True,
        *,
        passing_blamelist: Sequence[str] = (),
        failing_blamelist: Sequence[str] = (),
        remote: str = "https://pigweed.googlesource.com/pigweed/pigweed",
    ) -> recipe_test_api.TestData:
        def commit(shorthash: str) -> Commit:
            fullhash = (shorthash * 40)[0:40]

            return Commit(
                hash=fullhash, author=f"user{shorthash}", first_line=f"add {shorthash}"
            )

        props = InputProperties(
            enabled=value,
            passing_blamelist=[commit(x) for x in passing_blamelist],
            failing_blamelist=[commit(x) for x in failing_blamelist],
            remote=remote,
        )
        return self.m.properties(**{"$fuchsia/bisector": props})

    def not_in_bisection(self) -> recipe_test_api.TestData:
        return self.in_bisection(False)  # pragma: no cover

    def options(
        self,
        *,
        included_buckets: Sequence[str] = (),
        excluded_buckets: Sequence[str] = (),
        dry_run: bool = False,
        max_triggered_builds: int = 0,
        consoles: Sequence[str] = (),
        failed_builds_threshold: int = 0,
    ) -> Options:
        opts = Options(
            dry_run=dry_run,
            max_triggered_builds=max_triggered_builds,
            failed_builds_threshold=failed_builds_threshold,
        )
        opts.included_buckets.extend(included_buckets)
        opts.excluded_buckets.extend(excluded_buckets)
        opts.consoles.extend(consoles)
        return opts

    def commit40(self, n: int) -> str:
        assert isinstance(n, int)
        return ("c" + f"{n:06d}" * 7)[0:40]
