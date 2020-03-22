# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can
# found in the LICENSE file.

from recipe_engine import recipe_api


class ArtifactsApi(recipe_api.RecipeApi):
  """API for interacting with build and test artifacts"""

  def __init__(self, *args, **kwargs):
    super(ArtifactsApi, self).__init__(*args, **kwargs)
    # A GCS bucket (str) to which a package repository may be uploaded.
    self.gcs_bucket = None
    # A unique identifier (str) giving a namespace in the GCS bucket under
    # which a package repository may be uploaded.
    self.uuid = None

  def debug_symbol_url(self):
    """Returns the URL (str) of the artifact bucket's debug symbol path."""
    assert self.gcs_bucket
    return 'gs://%s/%s' % (self.gcs_bucket, 'debug')

  def package_repo_url(self, host=None):
    """Returns the URL (str) of an uploaded package repository.

    This assumes that we have already upload()ed to this bucket.

    Args:
      host (str or None): The hosting address of the package repository; if
       unprovided, the default GCS URL will be constructed.
    """
    assert self.gcs_bucket and self.uuid
    path = '%s/builds/%s/packages/repository' % (self.gcs_bucket, self.uuid)
    if host:
      return 'http://%s/%s' % (host, path)
    return 'gs://%s' % path

  def package_blob_url(self, host=None):
    """Returns the URL (str) of the blobs of an uploaded package repository.

    Args:
      host (str or None): The hosting address of the package repository; if
       unprovided, the default GCS URL will be constructed.
    """
    assert self.gcs_bucket
    path = '%s/blobs' % self.gcs_bucket
    if host:
      return 'http://%s/%s' % (host, path)
    return 'gs://%s' % path

  def image_url(self, host=None):
    """Returns the URL (str) of the uploaded images.

    Args:
      host (str or None): The hosting address of the images; if unprovided, the
       default GCS URL will be constructed.
    """
    assert self.gcs_bucket and self.uuid
    path = '%s/builds/%s/images' % (self.gcs_bucket, self.uuid)
    if host:
      return 'http://%s/%s' % (host, path)
    return 'gs://%s' % path

  def upload(self, step_name, build, timeout_secs=10 * 60):
    """Uploads built and assembled artifacts.

    This includes package metadata, blobs and keys.
    TODO(fxbug.dev/37264): This will eventually include most other uploads
    (e.g., debug binaries).

    Args:
      step_name (str): The name of the step.
      build (api.build.FuchsiaBuildResults): the results of a build.
      timeout_secs (int): A timeout for the step in seconds.
    """
    assert self.gcs_bucket and self.uuid
    self.m.step(
        step_name,
        [
            build.tool('artifactory'),
            'up',
            '-bucket',
            self.gcs_bucket,
            '-uuid',
            # TODO(fxb/47901): Remove this builds/ prefix once artifactory
            # uploads to builds/ by default.
            'builds/' + self.uuid,
            build.fuchsia_build_dir,
        ],
        infra_step=True,
        timeout=timeout_secs)
