# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence

from recipe_engine import recipe_test_api


class CIPDEnsureTestApi(recipe_test_api.RecipeTestApi):
    def get_packages(
        self, step_name: str, packages: dict[str, str]
    ) -> recipe_test_api.TestData:
        return self.step_data(
            f"{step_name}.read ensure file",
            self.m.file.read_text("\n".join((f"{p} {v}" for p, v in packages.items()))),
        )

    def get_platforms(
        self, step_name: str, platforms: Sequence[str]
    ) -> recipe_test_api.TestData:
        return self.step_data(
            f"{step_name}.read ensure file",
            self.m.file.read_text(
                f"$VerifiedPlatform {' '.join(p for p in platforms)}"
                if platforms
                else ""
            ),
        )

    def update_packages(
        self, step_name: str, packages: Sequence[str]
    ) -> recipe_test_api.TestData:
        return self.step_data(
            f"{step_name}.read ensure file",
            self.m.file.read_text("\n".join([f"{p} version:old" for p in packages])),
        )
