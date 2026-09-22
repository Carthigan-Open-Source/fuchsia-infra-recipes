# Copyright 2023 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING

from recipe_engine import recipe_api

if TYPE_CHECKING:  # pragma: no cover
    from . import DEPS


class TomlApi(recipe_api.RecipeApi):
    """Provides functions to parse TOML files."""

    m: DEPS

    def read_file(self, name, file_path, test_data=None):
        """Parse a TOML file and return its content as a dictionary.

        Args:
            name (str): The step name to assign.
            file_path (Path): The path to the TOML file.
            test_data (dict or list): Mock TOML data to return.
        """
        return self.m.step(
            name,
            [self.resource("parse_toml.py"), file_path],
            stdout=self.m.json.output(),
            step_test_data=lambda: self.m.json.test_api.output_stream(test_data),
        ).stdout
