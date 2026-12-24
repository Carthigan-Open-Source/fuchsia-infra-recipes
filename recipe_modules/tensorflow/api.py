# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from functools import cached_property, lru_cache
from typing import TYPE_CHECKING, cast

from recipe_engine import config_types, recipe_api, recipe_test_api

if TYPE_CHECKING:
    from . import DEPS


class TensorFlowApi(recipe_api.RecipeApi):
    """Provides functions to interact with TensorFlow installed via vpython."""

    m: DEPS

    @property
    def aot_compiler(self) -> config_types.Path:
        self._install()
        return self._venv_dir.joinpath("bin", "saved_model_cli")

    @property
    def path(self) -> config_types.Path:
        """Path to the TensorFlow installation directory."""
        return self._install()

    @property
    def vpython_spec(self) -> config_types.Path:
        """Path to a vpython spec file for scripts that depend on TF."""
        return self.resource("tensorflow.vpython")

    @cached_property
    def _venv_dir(self) -> config_types.Path:
        """Path to the root of the virtualenv containing TensorFlow."""
        return self.m.path.cleanup_dir / "tensorflow-venv"

    @lru_cache
    def _install(self) -> config_types.Path:
        """Installs TensorFlow and returns the path to the installation."""
        tensorflow_dir = self.m.step(
            "get tensorflow",
            [
                "vpython3",
                "-vpython-root",
                self._venv_dir,
                self.resource("get_tensorflow.py"),
            ],
            stdout=self.m.raw_io.output_text(add_output_log=True),
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.raw_io.test_api
            ).stream_output_text(
                str(
                    self._venv_dir.joinpath(
                        "lib", "python3.8", "site-packages", "tensorflow"
                    )
                )
            ),
        ).stdout.strip()
        return self.m.path.cast_to_path(tensorflow_dir)
