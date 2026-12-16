# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api, step_data

if TYPE_CHECKING:
    from . import DEPS


class BigQueryApi(recipe_api.RecipeApi):
    """APIs for BigQuery."""

    m: DEPS

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.project = None

    def query(
        self, step_name: str, sql: str, json_output: config_types.Path
    ) -> step_data.StepData:
        """Run a SQL query.

        Args:
            step_name (str): Name of the step.
            sql (str): The SQL query to run.
            json_output (Path): Path to JSON output.
        """
        assert self.project
        args = [
            "query",
            "-project",
            self.project,
            "-input",
            self.m.raw_io.input(sql),
            "-json-output",
            json_output,
        ]
        step = self._run(step_name, args)
        step.presentation.logs["query"] = sql
        return step

    @property
    def _bigquery_tool(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/infra/bigquery/${platform}",
        )

    def _run(self, step_name: str, args: list[Any]) -> step_data.StepData:
        return self.m.step(step_name, [self._bigquery_tool] + args)
