# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

FXT_PATH = 'fuchsia_internal/infra/fxt/${platform}'
FXT_VERSION = 'version:1'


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
    """
    args = [
        'launch',
        '-gcs-bucket',
        bucket,
        '-uuid',
        uuid,
        '-name',
        name,
    ]
    for project in projects:
      args += ['-project', project]
    self(step_name, args)

  def monitor(self, step_name, request_id):
    """Monitor external tests.

    Args:
      step_name (str): Name of the step.
      request_id (str): Launch request identifier.
    """
    args = [
        'monitor',
        '-request-id',
        request_id,
    ]
    self(step_name, args)

  def __call__(self, step_name, args):
    self._ensure()
    cmd = [self._fxt_client] + args
    return self.m.step(step_name, cmd)

  def _ensure(self):
    if self._fxt_client:
      return
    with self.m.step.nest('ensure fxt'):
      with self.m.context(infra_steps=True):
        pkgs = self.m.cipd.EnsureFile()
        pkgs.add_package(FXT_PATH, FXT_VERSION)
        cipd_dir = self.m.path['start_dir'].join('cipd', 'fxt')
        self.m.cipd.ensure(cipd_dir, pkgs)
        self._fxt_client = cipd_dir.join('fxt')
