# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api, step_data

if TYPE_CHECKING:
    from . import DEPS


class Python3Api(recipe_api.RecipeApi):
    """API for running scripts with python3."""

    m: DEPS

    def __call__(
        self, name: str, args: Iterable[str | config_types.Path], **kwargs: Any
    ) -> step_data.StepData:
        """Run a script using python3.

        It's generally preferred for each project to pin its own version of
        Python, so this should only be used for running resources scripts from
        lightweight CI-only recipes, or for testing projects for which it's
        infeasible to pin a Python version.

        Args:
            name (str): Name of the step.
            args (seq of string): Positional arguments to python.
            **kwargs (dict): Passed through to api.step().
        """
        cmd: list[config_types.Path | str] = [self._python3_path]
        cmd.extend(args)
        return self.m.step(name, cmd, **kwargs)

    @property
    def _python3_path(self) -> config_types.Path:
        exe_name = "bin/python3"
        if self.m.platform.is_win:
            exe_name += ".exe"
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "infra/3pp/tools/cpython3/${platform}",
            executable_path=exe_name,
        )
