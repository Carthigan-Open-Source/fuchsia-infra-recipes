# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence

from recipe_engine import recipe_test_api


class ReleaseTestApi(recipe_test_api.RecipeTestApi):
    def ref_to_release_version(
        self,
        test_data: str,
        nesting: str | None = None,
        rep: int | None = None,
        retcode: int | None = None,
    ) -> recipe_test_api.TestData:
        step_name = "map ref to release version"
        if nesting:
            step_name = f"{nesting}.{step_name}"
        if rep:
            step_name += f" ({int(rep)})"
        return self.step_data(
            step_name, self.m.raw_io.stream_output_text(test_data), retcode=retcode
        )

    def get_branches(
        self,
        branches: Sequence[str],
        remotes: bool = False,
        nesting: str | None = None,
    ) -> recipe_test_api.TestData:
        step_name = "get branches"
        if nesting:
            step_name = f"{nesting}.{step_name}"
        return self.m.git.branch(step_name, branches, remotes=remotes)

    def get_major_number(
        self, number: int, nesting: str | None = None
    ) -> recipe_test_api.TestData:
        step_name = "get major number"
        if nesting:
            step_name = f"{nesting}.{step_name}"
        return self.step_data(step_name, self.m.file.read_text(str(number)))
