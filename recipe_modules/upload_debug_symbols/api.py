# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

UPLOAD_DEBUG_SYMBOLS_VERSION = 'git_revision:1f5fbd639ca726e72d57fc0512dea88d79c96770'


class UploadDebugSymbolsApi(recipe_api.RecipeApi):
  """APIs for uploading debug symbols."""

  def __init__(self, *args, **kwargs):
    super(UploadDebugSymbolsApi, self).__init__(*args, **kwargs)
    self._upload_debug_symbols_tool = None

  def __call__(self,
               step_name,
               bucket,
               build_id_dirs,
               record=None):
    """
    Walk a list of .build-id dirs and upload all found debug symbols to GCS.
    Optionally publish a record of uploaded symbols to GCS path.

    Args:
      step_name (str): The name of the step produced.
      bucket (str): GCS bucket to upload symbols to.
      build_id_dirs (seq<Path>): Paths to .build-id dirs.
      record (str): GCS path to publish record of uploaded symbols. By
        default, does not upload a record.
    """
    self._ensure()
    step_args = [
        self._upload_debug_symbols_tool,
        '-bucket',
        bucket,
    ]
    if record is not None:
      step_args.extend(['-upload-record', record])
    step_args.extend(build_id_dirs)
    return self.m.step(step_name, step_args)

  def _ensure(self):
    """Ensures that the upload debug symbols tool is installed."""
    if not self._upload_debug_symbols_tool:
      with self.m.step.nest('ensure upload_debug_symbols'):
        with self.m.context(infra_steps=True):
          pkgs = self.m.cipd.EnsureFile()
          pkgs.add_package('fuchsia/infra/upload_debug_symbols/${platform}',
                           UPLOAD_DEBUG_SYMBOLS_VERSION)
          cipd_dir = self.m.path['start_dir'].join('cipd', 'upload_debug_symbols')
          self.m.cipd.ensure(cipd_dir, pkgs)
          self._upload_debug_symbols_tool = cipd_dir.join('upload_debug_symbols')
