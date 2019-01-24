# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api


# List of available targets.
TARGETS = ['x64', 'arm64']

# Canonical name for fvm.sparse.blk.
FVM_SPARSE_BLK_NAME = 'storage-sparse'

# (variant_name, switch) mapping Fuchsia GN variant names (as used in the
# variant property) to build-zircon.sh switches.
VARIANTS_ZIRCON = [
    ('host_asan', '-H'),
    # TODO(ZX-2197): Don't build Zircon with ASan when building Fuchsia
    # with ASan due to linking problems.  Long run, unclear whether we
    # want to enable ASan in Zircon pieces on Fuchsia ASan bots.
    #('asan', '-A'),
]

class FuchsiaBuildResults(object):
  """Represents a completed build of Fuchsia."""

  def __init__(self, api, target, zircon_build_dir, fuchsia_build_dir, checkout_root):
    assert target in TARGETS
    self._api = api
    self._zircon_build_dir = zircon_build_dir
    self._fuchsia_build_dir = fuchsia_build_dir
    self._target = target
    self._images = {}
    self._archives = {}
    self._checkout_root = checkout_root
    self._fvm_size = None

  @property
  def target(self):
    """The build target for this build."""
    return self._target

  @property
  def zircon_build_dir(self):
    """The directory where Zircon build artifacts may be found."""
    return self._zircon_build_dir

  @property
  def fuchsia_build_dir(self):
    """The directory where Fuchsia build artifacts may be found."""
    return self._fuchsia_build_dir

  @property
  def ids(self):
    return self._fuchsia_build_dir.join('ids.txt')

  @property
  def images(self):
    """Mapping between the canonical name of an image produced by the Fuchsia
       build to its path relative to the fuchsia build directory."""
    return self._images

  @property
  def archives(self):
    """Mapping between the canonical name of an archive produced by the Fuchsia
       build to the absolute path to that archive on the local disk."""
    return self._archives

  @property
  def checkout_root(self):
    """The Fuchsia checkout root."""
    return self._checkout_root

  @property
  def fvm_size(self):
    """Size of the fvm.sparse.blk produced by the build."""
    if self._fvm_size:
      return self._fvm_size

    if FVM_SPARSE_BLK_NAME not in self.images:
      return None
    fvm_tool_path = self.zircon_build_dir.join('tools', 'fvm')
    image_path = self.fuchsia_build_dir.join(
        self.images[FVM_SPARSE_BLK_NAME]['path'])
    fvm_size_result = self._api.step('fvm size',
        [fvm_tool_path, image_path, 'size'],
        stdout=self._api.raw_io.output(),
        step_test_data=lambda: self._api.raw_io.test_api.stream_output('123'))
    self._fvm_size = int(fvm_size_result.stdout)
    return self._fvm_size

  def upload_results(self, gcs_bucket):
    """Upload build results to a given GCS bucket."""
    assert gcs_bucket
    with self._api.step.nest('upload build results'):
      self._api.build._upload_build_results(self, gcs_bucket)


class FuchsiaBuildApi(recipe_api.RecipeApi):
  """APIs for building Fuchsia."""

  FuchsiaBuildResults = FuchsiaBuildResults

  def __init__(self, *args, **kwargs):
    super(FuchsiaBuildApi, self).__init__(*args, **kwargs)

  def _build_zircon(self, out_dir, target, variants, zircon_args, jobs, checkout_root):
    """Builds zircon for the specified target."""
    cmd = [
        checkout_root.join('scripts', 'build-zircon.sh'),
        '-v', # level one verbosity
        '-t',
        target,
        '-o',
        out_dir,
    ]
    if variants:
      for variant, switch in VARIANTS_ZIRCON:
        if variant in variants:
          cmd.append(switch)
    cmd.extend(['-j', jobs])
    if zircon_args:
      cmd.extend(zircon_args)
    self.m.step('zircon', cmd)

  def _upload_build_results(self,
                           build_results,
                           gcs_bucket):
    """Uploads artifacts from the build to Google Cloud Storage.

    More specifically, provided archive_gcs_bucket is set, this method uploads
    multiple sets of artifacts:
    * Images and tools necessary to boot Fuchsia
    * Package artifacts
    * GN and Ninja tracing data
    * Bloaty McBloatface data
    * Optionally, symbols for the Fuchsia binaries

    Args:
      build_results (FuchsiaBuildResults): The Fuchsia build results to get
        artifacts from.
      gcs_bucket (str): GCS bucket name to upload build results to.
    """
    assert gcs_bucket
    self.m.gsutil.ensure_gsutil()
    # Upload archives.
    for name, path in build_results.archives.iteritems():
      self.m.gsutil.upload_file_to_gcs(path, gcs_bucket)
    # Upload build metrics.
    self._upload_tracing_data(build_results, gcs_bucket)
    self._run_bloaty(build_results, gcs_bucket)
    self._upload_fvm_size(build_results)

  def _run_bloaty(self, build_results, gcs_bucket):
    """Runs bloaty on the specified build results.

    The data is generated by running Bloaty McBloatface on the binaries in the
    build results. If this is called more than once, it will only run once.
    This function requires the build_metrics_gcs_bucket property to have been
    set.

    Returns:
      A Path to the file containing the resulting bloaty data.
    """
    assert gcs_bucket
    with self.m.step.nest('ensure bloaty'):
      with self.m.context(infra_steps=True):
        cipd_dir = self.m.path['cleanup'].join('cipd')
        pkgs = self.m.cipd.EnsureFile()
        pkgs.add_package('fuchsia/tools/bloatalyzer/${platform}', 'latest')
        pkgs.add_package('fuchsia/third_party/bloaty/${platform}', 'latest')
        self.m.cipd.ensure(cipd_dir, pkgs)

    bloaty_file = self.m.path['cleanup'].join('bloaty.html')
    self.m.step(
        'bloaty',
        [
            cipd_dir.join('bloatalyzer'),
            '-bloaty',
            cipd_dir.join('bloaty'),
            '-input',
            build_results.ids,
            '-output',
            bloaty_file,
            # We can't include all targets because the page won't load, so limit the output.
            '-top-files',
            '50',
            '-top-syms',
            '50',
            '-format',
            'html',
            # Limit the number of jobs so that we don't overwhelm the bot.
            '-jobs',
            str(min(self.m.platform.cpu_count, 32)),
        ])
    self.m.gsutil.upload_file_to_gcs(bloaty_file, gcs_bucket, hash=False)

  def _upload_fvm_size(self, build_results):
    """Calculates the fvm size and uploads it to BigQuery.

    The upload also includes metadata about this build so that the data can
    be used to create a self-contained BigQuery table. See INTK-709 for context.
    """
    if not build_results.fvm_size:
      return
    fvm_size_data = {
      'builder_name': self.m.buildbucket.builder_name,
      # This field is set to a string in the BQ table schema because it's just
      # an opaque ID. The conversion from int to string that happens on the
      # BigQuery side is not what we want, so convert here.
      'build_id': str(self.m.buildbucket.build.id),
      'build_create_time_seconds': self.m.buildbucket.build.create_time.seconds,
      'gitiles_commit_host': self.m.buildbucket.gitiles_commit.host,
      'gitiles_commit_id': self.m.buildbucket.gitiles_commit.id,
      'gitiles_commit_project': self.m.buildbucket.gitiles_commit.project,
      'image_name': FVM_SPARSE_BLK_NAME,
      'image_size': build_results.fvm_size,
    }
    fvm_size_path = self.m.path['cleanup'].join('fvm_size.json')
    self.m.file.write_raw('write fvm size',
                          fvm_size_path,
                          self.m.json.dumps(fvm_size_data))
    self.m.bqupload.insert(
        'upload fvm size', 'fuchsia-infra', 'fuchsia_build', 'fvm_size',
        fvm_size_path)

  def _upload_tracing_data(self, build_results, gcs_bucket):
    """Uploads GN and ninja tracing results for this build to GCS"""
    # Only upload if the bucket is specified.
    gn_data = self._extract_gn_tracing_data(build_results)
    ninja_data = self._extract_ninja_tracing_data(build_results)
    self.m.gsutil.upload_file_to_gcs(gn_data, gcs_bucket, hash=False)
    self.m.gsutil.upload_file_to_gcs(ninja_data, gcs_bucket, hash=False)

  def _extract_ninja_tracing_data(self, build_results):
    """Extracts the tracing data from the .ninja_log.

    Args:
      build_results (FuchsiaBuildResults): The build results.

    Returns:
      A Path to the file containing the gn tracing data in Chromium's
      about:tracing html format.
    """
    with self.m.step.nest('ensure ninjatrace'):
      with self.m.context(infra_steps=True):
        cipd_dir = self.m.path['cleanup'].join('cipd')
        pkgs = self.m.cipd.EnsureFile()
        pkgs.add_package('fuchsia/tools/ninjatrace/${platform}', 'latest')
        self.m.cipd.ensure(cipd_dir, pkgs)

    trace = self.m.path['cleanup'].join('ninja_trace.json')
    html = self.m.path['cleanup'].join('ninja_trace.html')
    self.m.step(
        'ninja tracing', [
            cipd_dir.join('ninjatrace'),
            '-filename',
            build_results.fuchsia_build_dir.join('.ninja_log'),
            '-trace-json',
            trace,
        ],
        stdout=self.m.raw_io.output(leak_to=trace))
    return self._trace2html('ninja trace2html', trace, html, build_results.checkout_root)

  def _extract_gn_tracing_data(self, build_results):
    """Extracts the tracing data from this GN run.

    Args:
      build_results (FuchsiaBuildResults): The build results.

    Returns:
      A Path to the file containing the gn tracing data in Chromium's
      about:tracing html format.
    """
    return self._trace2html('gn trace2html',
                            self.m.path['cleanup'].join('gn_trace.json'),
                            self.m.path['cleanup'].join('gn_trace.html'),
                            build_results.checkout_root)

  def _trace2html(self, name, trace, html, checkout_root):
    """Converts an about:tracing file to HTML using the trace2html tool"""

    # Catapult is imported in manifest/garnet, so we abort if it wasn't included
    # in this checkout.
    # if self.m.path['third_party'].join('catapult') not in self.m.path:
    #     return
    self.m.python(
        name=name,
        script=checkout_root.join('third_party', 'catapult',
                                  'tracing', 'bin', 'trace2html'),
        args=['--output', html, trace])
    return html