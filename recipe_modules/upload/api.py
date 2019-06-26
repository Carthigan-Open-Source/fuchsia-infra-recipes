# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api


class UploadApi(recipe_api.RecipeApi):
  """API for uploading build and test results."""

  def file_to_gcs(self, source, bucket, subpath, build_id=None):
    """Uploads a file to GCS under a subpath specific to the given build.

    Will upload the file to:
    gs://fuchsia-infra/<bucket>/<build id>/<subpath or basename of file>

    Args:
      path (Path): A path to the file to upload.
      bucket (str): The name of the GCS bucket to upload to.
      subpath (str): The end of the destination path within the
        build-specific subdirectory.
      build_id (int|None): The build id that corresponds to this file.
        Defaults to the current buildbucket build id.
    Returns:
      The upload step.
    """
    self.m.gsutil.ensure_gsutil()
    return self.m.gsutil.upload(
        bucket=bucket,
        src=source,
        dst=self._absolute_gcs_path(subpath, build_id),
        link_name=subpath,
        name='upload %s to %s' % (subpath, bucket))

  def directory_to_gcs(self, source, bucket, subpath, build_id=None):
    """Uploads a directory to GCS under a subpath specific to the given build.

    Will upload the directory to:
    gs://fuchsia-infra/<bucket>/<build id>/<subpath>

    This operation preserves directory structure. It is also idempotent,
    because it uses `gsutil rsync` as opposed to `gsutil cp`.

    Args:
      path (Path): A path to the file to upload.
      bucket (str): The name of the GCS bucket to upload to.
      subpath (str): The end of the destination path within the
        build-specific subdirectory.
      build_id (int|None): The build id that corresponds to this directory.
        Defaults to the current buildbucket build id.
    Returns:
      The upload step.
    """
    self.m.gsutil.ensure_gsutil()
    return self.m.gsutil.rsync(
        bucket=bucket,
        src=source,
        dst=self._absolute_gcs_path(subpath, build_id),
        link_name=subpath,
        recursive=True,
        multithreaded=True,
        name='upload %s to %s' % (subpath, bucket))

  def _absolute_gcs_path(self, relative_path, build_id=None):
    build_id = build_id or self.m.buildbucket.build.id
    if build_id is None:  # pragma: no cover
      raise self.m.step.StepFailure('build id must be set')
    return 'builds/%s/%s' % (build_id, relative_path)

  def test_outputs_to_catapult(self, output_dir):
    """Uploads test outputs to Catapult from a specified directory.

    Uploads only Catapult HistogramSet JSON files with the expected catapult
    extension.

    Args:
      output_dir (Path): A directory containing catapult files produced by
        the tests.
    """
    self.m.catapult.ensure_catapult()
    for filepath in self.m.file.glob_paths(
        'locate catapult files',
        output_dir,
        pattern=self.m.catapult.FILE_PATTERN,
        test_data=['benchmark.catapult_json'],
    ):
      self._upload_file_to_catapult(filepath)

  def _upload_file_to_catapult(self, filepath):
    basename = self.m.path.basename(filepath)
    with self.m.step.nest('upload %s' % basename):
      self.m.catapult.upload(input_file=filepath, timeout='60s')
