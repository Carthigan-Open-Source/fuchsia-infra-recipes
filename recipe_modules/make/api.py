# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api, step_data

if TYPE_CHECKING:
    from . import DEPS


class MakeApi(recipe_api.RecipeApi):
    """APIs for interacting with GNU Make."""

    m: DEPS

    @property
    def path(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/third_party/make/${platform}",
            executable_path="",
        )

    def __call__(
        self,
        build_dir: config_types.Path,
        args: Iterable[str | config_types.Path] = (),
        step_name: str = "make",
        **kwargs: Any,
    ) -> step_data.StepData:
        cmd: list[config_types.Path | str] = [
            self.path / "bin" / "make",
        ]
        cmd.extend(args)
        with self.m.context(cwd=build_dir):
            return self.m.step(
                step_name,
                cmd,
                **kwargs,
            )
