# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

FXT_PATH = "fuchsia_internal/infra/fxt/${platform}"
FXT_VERSION = "version:4"


class FxtApi(recipe_api.RecipeApi):
    """APIs for the Fuchsia external tests client."""

    def __init__(self, *args, **kwargs):
        super(FxtApi, self).__init__(*args, **kwargs)
        self._fxt_client = None

    def launch(self, step_name, bucket, uuid, name, projects):
        """Launch tests in external infrastructure.

        Args:
          step_name (str): Name of the step.
          bucket (str): GCS bucket containing Fuchsia build artifacts.
          uuid (str): Unique identifier for a build.
          name (str): Name to register in external infrastructure.
          projects (seq(str)): Projects to trigger.

        Returns:
          dict:
            request_id (str): Launch request identifier.
            change_num (int): Launch request changelist number.
            workspace (str): Launch request workspace name.
        """
        args = [
            "launch",
            "-gcs-bucket",
            bucket,
            "-uuid",
            uuid,
            "-name",
            name,
            "-json-output",
            self.m.json.output(),
        ]
        for project in projects:
            args += ["-project", project]
        step = self(step_name, args)
        resp = step.json.output
        step.presentation.links["changelist"] = "http://cl/%s" % resp["change_num"]
        step.presentation.links["tests"] = "http://test/%s" % resp["request_id"]
        return resp

    def monitor(self, step_name, request_id):
        """Monitor external tests.

        Args:
          step_name (str): Name of the step.
          request_id (str): Launch request identifier.
        """
        args = [
            "monitor",
            "-request-id",
            request_id,
        ]
        self(step_name, args)

    def cleanup(self, step_name, workspace):
        """Cleanup external workspace.

        Args:
          step_name (str): Name of the step.
          workspace (str): Launch request workspace.
        """
        args = [
            "cleanup",
            "-workspace",
            workspace,
        ]
        self(step_name, args)

    def __call__(self, step_name, args):
        self._ensure()
        cmd = [self._fxt_client] + args
        return self.m.step(step_name, cmd)

    def _ensure(self):
        if self._fxt_client:
            return
        with self.m.step.nest("ensure fxt"):
            with self.m.context(infra_steps=True):
                pkgs = self.m.cipd.EnsureFile()
                pkgs.add_package(FXT_PATH, FXT_VERSION)
                cipd_dir = self.m.path["start_dir"].join("cipd", "fxt")
                self.m.cipd.ensure(cipd_dir, pkgs)
                self._fxt_client = cipd_dir.join("fxt")
