# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

ARTIFACTS_VERSION = 'git_revision:211d0d754c84136091204d1269ac443816e7f0a7'


class ArtifactsApi(recipe_api.RecipeApi):
  """ArtifactsApi provides access to Fuchsia's CI artifacts storage."""

  def __init__(self, *args, **kwargs):
    super(ArtifactsApi, self).__init__(*args, **kwargs)
    self._exe = None

  def __call__(self, *args, **kwargs):
    self._ensure_artifacts()
    assert self._exe
    command = [self._exe, args[0]] + list(args[1:])
    step_name = kwargs.pop('name', 'artifacts ' + command[1])
    return self.m.step(step_name, command, **kwargs)

  def _ensure_artifacts(self):
    if self._exe:
      return None
    with self.m.step.nest('ensure artifacts'):
      with self.m.context(infra_steps=True):
        pkgs = self.m.cipd.EnsureFile()
        pkgs.add_package('fuchsia/tools/artifacts/${platform}',
                         ARTIFACTS_VERSION)
        cipd_dir = self.m.path['start_dir'].join('cipd', 'artifacts')
        self.m.cipd.ensure(cipd_dir, pkgs)
        self._exe = cipd_dir.join('artifacts')
        return self._exe

  # TODO(kjharland): add a method to the artifacts tool for this and stop delegating to
  # the gsutil module.
  def store_bb_build_output(self, gcs_bucket, src_path):
    """Stores a file in the GCS bucket and folder for the current BuildBucket build.

    Args:
      gcs_bucket (string): The Cloud Storage bucket to use.
      src_path (Path): The path to the local file to upload.
    """
    return self.m.gsutil.upload_file_to_gcs(
        source=src_path,
        bucket=gcs_bucket,
        subpath=self.m.path.basename(src_path),
    )

  def store_test_outputs(self, gcs_bucket, test_env, test_outputs):
    """Stores test outputs in the GCS bucket and folder for the current BuildBucket build.

    Args:
      gcs_bucket (string): The Cloud Storage bucket to use.
      test_env (string): The canonical name of the test environment.
      test_outputs_json (List): A list of dicts each having the following properties:
        - name (string): The name of the test (e.g. //garnet/foo:foo_test)
        - output_file (string): The path to the output file relative to the cwd

    Returns:
      The result of running a Step to upload test outputs.
    """
    return self(
        'storetestoutputs',
        '-bucket=' + gcs_bucket,
        '-build=' + str(self.m.buildbucket.build_id),
        '-testenv=' + test_env,
        self.m.json.input(test_outputs),
    )
