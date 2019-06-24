# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

# Please use led to test fuchsia recipe runs when updating this pin.
UPLOAD_DEBUG_SYMBOLS_CIPD_VERSION = 'git_revision:6a50ad74d6deba0f28d7fe38eb22b0badbcbe818'


class UploadDebugSymbolsApi(recipe_api.RecipeApi):
  """API for uploading debug symbols."""

  def __init__(self, *args, **kwargs):
    super(UploadDebugSymbolsApi, self).__init__(*args, **kwargs)
    self._upload_debug_symbols_tool = None

  def __call__(self, step_name, gcs_bucket, paths):
    """
    Invoke upload debug symbols command.

    Args:
      step_name (str): The name of the step produced.
      gcs_bucket (str): GCS bucket to upload to.
      paths (seq[Path]): Paths to debug symbol build-id dirs.
    """
    self._ensure_upload_debug_symbols()
    cmd = [
        self._upload_debug_symbols_tool,
        '-bucket=' + gcs_bucket,
    ]
    cmd.extend(paths)
    return self.m.step(step_name, cmd)

  def _ensure_upload_debug_symbols(self):
    """
    Ensure that upload_debug_symbols tool is installed.
    """
    if not self._upload_debug_symbols_tool:
      with self.m.step.nest('ensure upload_debug_symbols'):
        with self.m.context(infra_steps=True):
          pkgs = self.m.cipd.EnsureFile()
          pkgs.add_package('fuchsia/tools/upload_debug_symbols/${platform}',
                           UPLOAD_DEBUG_SYMBOLS_CIPD_VERSION)
          cipd_dir = self.m.path['start_dir'].join('cipd',
                                                   'upload_debug_symbols')
          self.m.cipd.ensure(cipd_dir, pkgs)
          self._upload_debug_symbols_tool = cipd_dir.join(
              'upload_debug_symbols')
