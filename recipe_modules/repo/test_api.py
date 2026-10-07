# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterable

from recipe_engine import recipe_test_api


class RepoTestApi(recipe_test_api.RecipeTestApi):
    def snapshot(
        self, step_name: str, projects: Iterable[str]
    ) -> recipe_test_api.TestData:
        ret = self.step_data(
            f"{step_name}.repo list",
            stdout=self.m.raw_io.output_text(
                "\n".join([f"{p} : {p}" for p in projects])
            ),
        )
        for p in projects:
            ret += self.step_data(
                f"{step_name}.get {p} HEAD",
                stdout=self.m.raw_io.output_text("foo"),
            )
        return ret
