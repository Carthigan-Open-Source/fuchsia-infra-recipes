# Copyright 2020 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from recipe_engine import config_types, recipe_api, recipe_test_api

if TYPE_CHECKING:
    from . import DEPS


class YamlApi(recipe_api.RecipeApi):
    """Provides functions to read/write YAML files."""

    m: DEPS

    def read_file(
        self,
        name: str,
        file_path: config_types.Path | str,
        test_data: dict[str, Any] | list[Any] | None = None,
    ) -> Any:
        """Parse a yaml file and return its content as a dictionary.

        Args:
            name (str): The step name to assign.
            file_path (Path): The path to the YAML file.
            test_data (dict or list): Mock YAML data to return.
        """
        return self.m.step(
            name,
            [self.resource("parse_yaml.py"), file_path],
            stdout=self.m.json.output(),
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.json.test_api
            ).output_stream(test_data),
        ).stdout

    def write_file(
        self, name: str, file_path: config_types.Path | str, data: Any
    ) -> None:
        """Writes the given data dictionary to dest as yaml.

        Args:
            name (str): The step name to assign.
            file_path (Path): The path to the YAML file to write.
            data (dict): The data to write to the file.
        """
        self.m.step(
            name,
            [self.resource("write_yaml.py"), file_path, self.m.json.dumps(data)],
        )
