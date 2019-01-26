# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

import os
import re

# List of available targets.
TARGETS = ['x64', 'arm64']

# Canonical name for fvm.sparse.blk.
FVM_SPARSE_BLK_NAME = 'storage-sparse'
# File in build in which the max allowable fvm.sparse.blk size is written.
MAX_FVM_SIZE_FILENAME = 'max_fvm_size.txt'

# (variant_name, switch) mapping Fuchsia GN variant names (as used in the
# variant property) to build-zircon.sh switches.
VARIANTS_ZIRCON = [
    ('host_asan', '-H'),
    # TODO(ZX-2197): Don't build Zircon with ASan when building Fuchsia
    # with ASan due to linking problems.  Long run, unclear whether we
    # want to enable ASan in Zircon pieces on Fuchsia ASan bots.
    #('asan', '-A'),
]

# Image manifest names produced by the build.
IMAGES_JSON = 'images.json'
ZEDBOOT_IMAGES_JSON = 'zedboot_images.json'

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

  def check_fvm_size(self):
    """Verifies that the fvm size does not exceed the maximum."""
    with self._api.step.nest('check fvm size'):
      max_fvm_size_file = self.fuchsia_build_dir.join(MAX_FVM_SIZE_FILENAME)
      max_size = int(self._api.file.read_text(
          'read size',
          source=max_fvm_size_file,
          test_data='1000',
      ))
      # A max size of zero by convention means that there is no maximum.
      if max_size > 0:
        assert self.fvm_size < max_size, '%s has size %d; must be under %d' % (
            FVM_SPARSE_BLK_NAME, self._fvm_size, max_size
        )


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

  def _build_fuchsia(self, build, build_type, packages, variants, gn_args,
                     ninja_targets, board, product, collect_build_metrics,
                     build_for_testing, archives_to_build, jobs):
    """Builds fuchsia given a FuchsiaBuildResults and other GN options."""
    with self.m.step.nest('build fuchsia'):
      # Set the path to GN and Ninja executables since they are not installed from CIPD.
      self.m.gn.set_path(build.checkout_root.join('buildtools', 'gn'))
      self.m.ninja.set_path(build.checkout_root.join('buildtools', 'ninja'))

      fuchsia_gn_args = self._gn_args(
          board=board,
          build_type=build_type,
          is_debug=build_type == 'debug',
          packages=packages,
          product=product,
          target=build.target,
          variants=variants,
      ) + list(gn_args)

      full_gn_args =  [
        build.fuchsia_build_dir,
        '--check',
        '--args=%s' % ' '.join(fuchsia_gn_args),
      ]

      if collect_build_metrics:
        tracelog_path = str(self.m.path['cleanup'].join('gn_trace.json'))
        full_gn_args.append('--tracelog=%s' % tracelog_path)

      self.m.gn('gen', *full_gn_args)

      # gn gen will have produced the image manifest. Read it in, ensure that
      # images needed for testing will be built, and record the paths on disk
      # where the produced images will be found.
      # TODO(BLD-253): Point to the schema once there is one.
      image_manifest = self.m.json.read(
          'read image manifest',
          build.fuchsia_build_dir.join(IMAGES_JSON),
          step_test_data=lambda: self.test_api.mock_image_manifest(build.target),
      ).json.output

      zedboot_image_manifest = self.m.json.read(
          'read zedboot image manifest',
          build.fuchsia_build_dir.join(ZEDBOOT_IMAGES_JSON),
          step_test_data=lambda: self.test_api.mock_zedboot_image_manifest(),
      ).json.output

      image_manifest.extend(zedboot_image_manifest)

      for image in image_manifest:
        name = image['name']
        path = image['path']
        type = image['type']

        # If an image is used in paving or netbooting, its manifest entry will
        # specify what flags to pass to the bootserver when doing so;
        # conversely, if these arguments are present, we know the image is
        # needed for this.
        used_for_testing = (
          image.get('bootserver_pave', []) or # used to pave
          image.get('bootserver_netboot', []) or # used to netboot
          name in ['qemu-kernel', 'storage-full'] # used for qemu
        )
        include_image = build_for_testing and used_for_testing

        include_archive = name in archives_to_build and type == 'tgz'

        if include_image or include_archive:
          ninja_targets.append(path)
          if include_image:
            build.images[name] = image
          else:
            full_path = self.m.path.abs_to_path(
                self.m.path.abspath(
                    build.fuchsia_build_dir.join(path)
                )
            )
            build.archives[name] = full_path

      # ids.txt is needed for symbolization.
      if build_for_testing:
        ninja_targets.append('ids.txt')

      # TODO(IN-882): Once the following two archives are added to images.json,
      # the following logic will happen automatically in the above for-loop.
      if 'package-archive' in archives_to_build:
        ninja_targets.append('build/gn:package_archive')
        build.archives['package-archive'] = (
            build.fuchsia_build_dir.join('packages.tar.gz')
        )

      if 'breakpad-symbol-archive' in archives_to_build:
        ninja_targets.append('build/gn:breakpad_symbols')
        build.archives['breakpad-symbols-archive'] = (
            build.fuchsia_build_dir.join('breakpad_symbols',
                                         'breakpad_symbols.tar.gz')
        )

      self.m.ninja(
          build_dir=build.fuchsia_build_dir,
          targets=ninja_targets,
          job_count=jobs,
      )

      # NOTE: Until zircon is built with GN and we have a unified build
      # directory, we simulate this by symlinking* zircon images into the
      # fuchsia build directory. The upstream isolated recipe module
      # requires isolating files at a fixed root, and this is most conveniently
      # taken to be the fuchsia build directory.
      # TODO(crbug.com/917604): *Actually we copy instead of symlink until the
      # attached isolated symlinking bug is fixed, which prevents symlinked
      # files from registering as downloadable from the isolate server.
      for name, image in build.images.iteritems():
        current_path = self.m.path.abs_to_path(
            self.m.path.abspath(
                build.fuchsia_build_dir.join(image['path'])
            )
        )
        if build.zircon_build_dir.is_parent_of(current_path):
          filename = self.m.path.basename(current_path)
          new_filename = '%s-created_by_recipe%s' % (os.path.splitext(filename))
          new_path = build.fuchsia_build_dir.join(new_filename)
          self.m.file.copy('copy %s to fuchsia build dir' % name,
                           current_path, new_path)
          build.images[name]['path'] = new_filename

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

  def _gn_args(self,
               target,
               is_debug=False,
               board=None,
               build_type=None,
               packages=(),
               product=None,
               variants=()):
    """Creates Fuchsia-specific GN command line arguments.

    GN's declare_args() macro allows the GN client to define their own command line flags.
    This adapter converts Fuchia's declared args to a list of strings for GN.
    """
    args = [
      'target_cpu="%s"' % target,
      'is_debug=%s' % ('true' if is_debug else 'false'),
      'gocache_dir="%s"' % self.m.path['cache'].join('go'),
    ]

    if board:
      args.append('import("//%s") ' % board)

    if packages:
      fuchsia_packages_format = 'fuchsia_packages=[%s]'
      # if board is set, append to fuchsia_packages.
      # board set fuchsia_packages, we don't want to overwrite.
      if board:
        fuchsia_packages_format = 'fuchsia_packages+=[%s]'

      args.append(
          fuchsia_packages_format % ','.join('"%s"' % pkg for pkg in packages))

    if product:
      args.append('import("//%s") ' % product)


    args.extend({
      'lto': [
          'use_lto=true',
          'use_thinlto=false',
      ],
      'thinlto': [
          'use_lto=true',
          'use_thinlto=true',
          'thinlto_cache_dir="%s"' % self.m.path['cache'].join('thinlto'),
      ],
    }.get(build_type, []))

    if variants:
      # Apply double-quotes to `select_variant_shortcut`s (a string;
      # e.g host-asan), but do not for `selector`s (a scope;
      # e.g {variant="asan-fuzzer" target_type=["fuzzed_executable"]})
      args.append(
          'select_variant=[%s]' % ','.join(['%s' % v if re.match('^{.*}$', v) else '"%s"' % v for v in variants]))

    return args