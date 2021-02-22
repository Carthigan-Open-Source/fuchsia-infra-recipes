# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

BQUPLOAD_CIPD_VERSION = "git_revision:d85fe78f303c3e969f815121e17c8b08868039ef"


class BquploadApi(recipe_api.RecipeApi):
    """BquploadApi provides support for BigQuery upload."""

    @property
    def _bqupload_tool(self):
        """Ensures that the bqupload Go binary is installed."""
        return self.m.cipd.ensure_tool(
            "infra/tools/bqupload/${platform}", BQUPLOAD_CIPD_VERSION
        )

    def _run(self, name, cmd, ignore_failure=False, step_test_data=None):
        """Returns a bqupload command step."""
        return self.m.step(
            name,
            [self._bqupload_tool] + list(cmd),
            ok_ret="all" if ignore_failure else (0,),
            step_test_data=step_test_data,
        )

    def insert(
        self, step_name, project, dataset, table, data_file, ignore_failure=False
    ):
        """Inserts a data file into a BigQuery table.

        Args:
          step_name (str): name of the step.
          project (str): id of the gcloud project.
          dataset (str): name of the BigQuery dataset.
          table (str): name of the BigQuery table.
          data_file (Path or Placeholder): path to the json file that contains
            data to insert into a BigQuery table.
        """
        table_path = "%s.%s.%s" % (project, dataset, table)
        return self._run(
            step_name, [table_path, data_file], ignore_failure=ignore_failure
        )
