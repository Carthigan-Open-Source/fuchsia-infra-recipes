# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can
# found in the LICENSE file.

from recipe_engine import recipe_api


class AssemblyApi(recipe_api.RecipeApi):
  """API for post-build assembly steps

  TODO(fxbug.dev/10429): Add methods and functionality to this module
  sparingly so that we can properly formalize just what "assembly" is
  and what interface it exposes.
  """

  def upload(self, step_name, build, gcs_bucket):
    """Uploads built and assembled artifacts.

    This includes package metadata, blobs and keys.
    TODO(fxbug.dev/37264): This will eventually include most other uploads
    (e.g., debug binaries).

    Args:
      step_name (str): The name of the step.
      build (api.build.FuchsiaBuildResults): the results of a build.
      gcs_bucket (str): a GCS bucket to upload to.
    """
    self.m.step(step_name, [
        build.tool('artifactory'),
        'up',
        '-root', 'gs://%s' % gcs_bucket,
        '-uuid', self.m.buildbucket_util.id,
        build.fuchsia_build_dir,
    ]) # yapf: disable
