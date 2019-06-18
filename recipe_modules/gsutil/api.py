# Copyright 2016 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api


class GSUtilApi(recipe_api.RecipeApi):
  """GSUtilApi provides support for GSUtil."""

  def __init__(self, *args, **kwargs):
    super(GSUtilApi, self).__init__(*args, **kwargs)
    self._gsutil_tool = None

  def __call__(self, *args, **kwargs):
    """Return a step to run arbitrary gsutil command."""
    assert self._gsutil_tool
    name = kwargs.pop('name', 'gsutil ' + args[0])
    infra_step = kwargs.pop('infra_step', True)
    cmd_prefix = []
    # Note that metadata arguments have to be passed before the command.
    metadata = kwargs.pop('metadata', [])
    if metadata:
      for k, v in sorted(metadata.iteritems(), key=lambda (k, _): k):
        field = self._get_metadata_field(k)
        param = (field) if v is None else ('%s:%s' % (field, v))
        cmd_prefix.extend(['-h', param])
    if kwargs.pop('parallel_upload', False):
      cmd_prefix.extend(
          ['-o', 'GSUtil:parallel_composite_upload_threshold=50M'])
    if kwargs.pop('multithreaded', False):
      cmd_prefix.extend(['-m'])
    cmd_prefix.extend([
        '-o',
        'GSUtil:software_update_check_period=0',
    ])
    return self.m.python(
        name,
        self._gsutil_tool,
        cmd_prefix + list(args),
        venv=self.resource('gsutil.vpython'),
        infra_step=infra_step,
        **kwargs)

  @recipe_api.non_step
  def normalize(self, url):
    """Normalize a GS URL using the gs:// URL prefix."""
    gs_prefix = 'gs://'
    # Defines the regex that matches a normalized URL.
    for prefix in (
        gs_prefix,
        'https://storage.cloud.google.com/',
        'https://storage.googleapis.com/',
    ):
      if url.startswith(prefix):
        return gs_prefix + url[len(prefix):]
    raise AssertionError("%s cannot be normalized" % url)

  @recipe_api.non_step
  def join(self, *parts):
    """Constructs a GS path from composite parts."""
    return '/'.join(p.strip('/') for p in parts)

  @classmethod
  def _http_url(cls, bucket, dest, unauthenticated_url=False):
    if unauthenticated_url:
      base = 'https://storage.googleapis.com/%s/%s'
    else:
      base = 'https://storage.cloud.google.com/%s/%s'
    return base % (bucket, dest)

  @classmethod
  def _directory_listing_url(cls, bucket, dest):
    """Returns the URL for a GCS bucket subdirectory listing in the GCP
    console.
    """
    return 'https://console.cloud.google.com/storage/browser/%s/%s' % (bucket,
                                                                       dest)

  @staticmethod
  def _get_metadata_field(name, provider_prefix=None):
    """Returns: (str) the metadata field to use with Google Storage

    The Google Storage specification for metadata can be found at:
    https://developers.google.com/storage/docs/gsutil/addlhelp/WorkingWithObjectMetadata
    """
    # Already contains custom provider prefix
    if name.lower().startswith('x-'):
      return name

    # See if it's innately supported by Google Storage
    if name in (
        'Cache-Control',
        'Content-Disposition',
        'Content-Encoding',
        'Content-Language',
        'Content-MD5',
        'Content-Type',
    ):
      return name

    # Add provider prefix
    if not provider_prefix:
      provider_prefix = 'x-goog-meta'
    return '%s-%s' % (provider_prefix, name)

  def ensure_gsutil(self, version=None):
    if self._gsutil_tool:
      return self._gsutil_tool

    with self.m.step.nest('ensure_gsutil'):
      with self.m.context(infra_steps=True):
        pkgs = self.m.cipd.EnsureFile()
        pkgs.add_package('infra/tools/gsutil', version or 'latest')
        cipd_dir = self.m.path['start_dir'].join('cipd', 'gsutil')
        self.m.cipd.ensure(cipd_dir, pkgs)
        self._gsutil_tool = cipd_dir.join('gsutil')
        return self._gsutil_tool

  def upload(self,
             bucket,
             src,
             dst,
             link_name='gsutil.upload',
             unauthenticated_url=False,
             recursive=False,
             **kwargs):
    if recursive:
      # `gsutil cp -r` fails if the source directory is empty, so instead we
      # use the `rsync` command for directories.
      args = ['rsync', '-r']
      kwargs['multithreaded'] = True
    else:
      args = ['cp']
    args.extend([src, 'gs://%s/%s' % (bucket, dst)])
    step = self(*args, **kwargs)
    if link_name:
      if recursive:
        link_url = self._directory_listing_url(bucket, dst)
      else:
        link_url = self._http_url(
            bucket, dst, unauthenticated_url=unauthenticated_url)
      step.presentation.links[link_name] = link_url
    return step

  def copy(self,
           src_bucket,
           src,
           dst_bucket,
           dst,
           link_name='gsutil.copy',
           unauthenticated_url=False,
           **kwargs):
    step = self('cp', 'gs://%s/%s' % (src_bucket, src),
                'gs://%s/%s' % (dst_bucket, dst), **kwargs)
    if link_name:
      step.presentation.links[link_name] = self._http_url(
          dst_bucket, dst, unauthenticated_url=unauthenticated_url)
    return step

  def upload_file_to_gcs(self,
                         path,
                         bucket,
                         subpath=None,
                         build_id=None,
                         recursive=False):
    """Uploads a file or directory to a GCS bucket.

    Will upload the file to
    gs://fuchsia-infra/<bucket>/<build id>/<subpath or basename of file>

    Args:
      path (Path): A path to the file or directory to upload.
      bucket (str): The name of the GCS bucket to upload to.
      subpath (str|None): If set, used as the end of the destination path; else
        basename(path) is used.
      build_id (int|None): The build_id defining the folder to upload the file to.
        If unspecified, the current build id will be used
      recursive: If set and path is a directory, the contents of the directory
        will be uploaded recursively, preserving subdirectory structure
        (consider calling upload_directory_to_gcs instead).
    Returns:
      The upload step.
    """
    self.m.gsutil.ensure_gsutil()

    # The destination path is based on the buildbucket ID and the basename
    # of the local file.
    if not build_id:
      if not self.m.buildbucket.build_id:  # pragma: no cover
        raise self.m.step.StepFailure(
            'one of build_id or buildbucket.build_id must be set')
      build_id = self.m.buildbucket.build_id
    basename = self.m.path.basename(path)
    dst = 'builds/%s/%s' % (build_id, subpath or basename)
    return self.upload(
        bucket=bucket,
        src=path,
        dst=dst,
        link_name=basename,
        name='upload %s to %s' % (basename, bucket),
        recursive=recursive)

  def upload_directory_to_gcs(self, path, bucket, subpath=None, build_id=None):
    return self.upload_file_to_gcs(
        path, bucket, subpath, build_id, recursive=True)
