# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

BIGQUERY_PATH = "fuchsia/infra/bigquery/${platform}"
BIGQUERY_VERSION = "git_revision:315f9e290334a63cd265c67000069b82323d732f"


class BigQueryApi(recipe_api.RecipeApi):
    """APIs for BigQuery."""

    def __init__(self, *args, **kwargs):
        super(BigQueryApi, self).__init__(*args, **kwargs)
        self.project = None

    def __call__(self, step_name, args):
        return self.m.step(step_name, [self._bigquery_tool] + args)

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
        step = self(step_name, args)
        step.presentation.logs["query"] = sql
        return step

    @property
    def _bigquery_tool(self):
        return self.m.cipd.ensure_tool(BIGQUERY_PATH, BIGQUERY_VERSION)
