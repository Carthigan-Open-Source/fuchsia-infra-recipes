# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import datetime

from recipe_engine import recipe_api


class GitilesApi(recipe_api.RecipeApi):
    """Module for polling a Git repository using the Gitiles web interface."""

    # pylint: disable=too-many-positional-arguments
    def log(self, url, treeish, limit=100, step_name=None, test_data=None, **kwargs):
        """Returns the most recent commits for treeish object.

        Args:
            url (str): base URL of the remote repository.
            treeish (str): tree object identifier.
            limit (int): number of commits to limit the fetching to. The default
                of 100 matches the default limit of the 'gitiles log' CLI.
            step_name (str): custom name for this step (optional).
            test_data (list of dict): result data to use in recipe testing.
            **kwargs: Passed through to self._run().
        """
        cmd = [
            "log",
            "-json-output",
            self.m.json.output(),
        ]
        if limit:
            cmd.extend(["-limit", limit])
        cmd.extend([url, treeish])
        if test_data is not None:
            kwargs["step_test_data"] = lambda: self.m.json.test_api.output(test_data)
        step_name = step_name or f"gitiles log: {treeish}"
        return self._run(step_name, cmd, **kwargs).json.output

    def fetch(self, host, project, path, ref="main", test_data=None, **kwargs):
        """Fetches raw file content from a Gitiles repository.

        Args:
            host (str): The Gerrit hostname.
            project (str): The project name.
            path (str): The path to the file relative to the project root.
            ref (str): A ref to fetch from.
            test_data (bytes): Test file contents.

        Returns:
            Raw file content.
        """
        cmd = [
            "download-file",
            f"https://{host}/{project}",
            ref,
            path,
        ]

        if test_data:
            kwargs["step_test_data"] = lambda: self.m.raw_io.test_api.stream_output(
                test_data
            )

        return self._run(
            kwargs.pop("step_name", "fetch"),
            cmd,
            stdout=self.m.raw_io.output(),
            **kwargs,
        ).stdout

    @property
    def _gitiles_path(self):
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "infra/tools/luci/gitiles/${platform}",
        )

    def _run(self, step_name, cmd, **kwargs):
        full_cmd = [self._gitiles_path]
        full_cmd.extend(cmd)
        return self.m.step(
            step_name,
            full_cmd,
            infra_step=True,
            timeout=datetime.timedelta(minutes=5),
            **kwargs,
        )
