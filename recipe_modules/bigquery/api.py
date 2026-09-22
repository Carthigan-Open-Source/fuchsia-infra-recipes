# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING

from recipe_engine import recipe_api

if TYPE_CHECKING:  # pragma: no cover
    from . import DEPS


class BigQueryApi(recipe_api.RecipeApi):
    """APIs for BigQuery."""

    m: DEPS

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.project = None

    def query(self, step_name, sql, json_output):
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
    def _bigquery_tool(self):
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/infra/bigquery/${platform}",
        )

    def _run(self, step_name, args):
        return self.m.step(step_name, [self._bigquery_tool] + args)
