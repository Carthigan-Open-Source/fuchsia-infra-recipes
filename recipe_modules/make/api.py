# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING

from recipe_engine import recipe_api

if TYPE_CHECKING:  # pragma: no cover
    from . import DEPS


class MakeApi(recipe_api.RecipeApi):
    """APIs for interacting with GNU Make."""

    m: DEPS

    @property
    def path(self):
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/third_party/make/${platform}",
            executable_path="",
        )

    def __call__(
        self,
        build_dir,
        args=(),
        step_name="make",
        **kwargs,
    ):
        cmd = [
            self.path / "bin" / "make",
        ]
        cmd.extend(args)
        with self.m.context(cwd=build_dir):
            return self.m.step(
                step_name,
                cmd,
                **kwargs,
            )
