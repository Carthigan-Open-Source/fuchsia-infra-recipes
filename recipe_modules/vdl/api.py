# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

CIPD_PREFIX = "fuchsia_internal/vdl/${platform}"
VERSION_TAG = "latest"


class VDLApi(recipe_api.RecipeApi):
    """Fetches VDL from CIPD."""

    def __init__(self, *args, **kwargs):
        super(VDLApi, self).__init__(*args, **kwargs)
        self._vdl_path = None

    def _ensure_vdl(self):
        """Fetches and installs VDL from CIPD."""
        with self.m.step.nest("ensure vdl"):
            with self.m.context(infra_steps=True):
                ensure_file = self.m.cipd.EnsureFile()
                ensure_file.add_package(CIPD_PREFIX, VERSION_TAG)

                tmp_dir = self.m.path.mkdtemp("vdl")
                self.m.cipd.ensure(root=tmp_dir, ensure_file=ensure_file)
                self._vdl_path = tmp_dir.join("device_launcher")

    @property
    def vdl_path(self):
        if not self._vdl_path:
            self._ensure_vdl()
        return self._vdl_path
