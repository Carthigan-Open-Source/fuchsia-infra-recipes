# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from contextlib import contextmanager
from recipe_engine import recipe_api

import os
import re

from fvm import FvmImage

# Host architecture -> number of bits -> host platform name.
# Add to this dictionary as we support building on more devices.
HOST_PLATFORMS = {
    'intel': {
        64: 'x64',
    },
}

# List of available targets.
TARGETS = ['x64', 'arm64']

# List of available build types.
BUILD_TYPES = ['debug', 'release', 'thinlto', 'lto']

# List of canonical names for archives that the build can produce.
ARCHIVES = [
    'archive',  # Images and scripts for paving/netbooting.
    'package-archive',  # Package metadata, blobs, and tools.
    'symbol-archive',  # Metadata for symbolization.
    'breakpad-symbol-archive',  # Breakpad symbols.
]

# Canonical name for fvm.blk.
STORAGE_FULL = 'storage-full'
# Canonical name for fvm.sparse.blk.
STORAGE_SPARSE = 'storage-sparse'

# File in build in which the max allowable fvm.sparse.blk size is written.
MAX_STORAGE_SPARSE_FILENAME = 'max_fvm_size.txt'

# (variant_name, switch) mapping Fuchsia GN variant names (as used in the
# variant property) to build-zircon.sh switches.
VARIANTS_ZIRCON = [
    ('host_asan', '-H'),
    # TODO(ZX-2197): Don't build Zircon with ASan when building Fuchsia
    # with ASan due to linking problems.  Long run, unclear whether we
    # want to enable ASan in Zircon pieces on Fuchsia ASan bots.
    #('asan', '-A'),
]

# Manifests produced by the build.
IMAGES_JSON = 'images.json'
ZEDBOOT_IMAGES_JSON = 'zedboot_images.json'
TESTS_JSON = 'tests.json'
PSEUDO_TESTS_JSON = 'pseudo_tests.json'
ZIRCON_JSON = 'zircon.json'

# Name of BigQuery project and table for uploading artifacts.
BIGQUERY_PROJECT = 'fuchsia-infra'
BIGQUERY_ARTIFACTS_DATASET = 'artifacts'

# Name of the build results manifest to isolate.
BUILD_RESULTS_JSON = 'build_results.json'

# Please use led to test fuchsia recipe runs when updating these pins.
UPLOAD_DEBUG_SYMBOLS_CIPD_VERSION = 'git_revision:284bb291e2b7bbdae7211195942d483ea0492ccd'


class FuchsiaBuildResults(object):
  """Represents a completed build of Fuchsia."""

  def __init__(self,
               api,
               target,
               variants,
               build_type,
               fuchsia_build_dir,
               checkout_root,
               board,
               product,
               images=None,
               archives=None):
    assert target in TARGETS
    self._api = api
    self._fuchsia_build_dir = fuchsia_build_dir
    self._target = target
    self._variants = variants
    self._build_type = build_type
    self._images = images if images else {}
    self._archives = archives if archives else {}
    self._checkout_root = checkout_root
    self._board = board
    self._product = product
    self._storage_sparse = None
    self._storage_full = None
    # By convention, a maximum size of 0 means there is no maximum; -1 is to
    # distinguish from that initial state.
    self._max_storage_sparse_size = -1

  def get_artifacts(self, shards=None):
    """Extracts BuildArtifacts from these FuchsiaBuildResults."""
    return self._api.testing.BuildArtifacts(
        fuchsia_build_dir=self._fuchsia_build_dir,
        symbolize_tool=self.symbolize_tool,
        llvm_symbolizer=self.llvm_symbolizer,
        llvm_profdata=self.llvm_profdata,
        llvm_cov=self.llvm_cov,
        minfs=self.minfs,
        zbi=self.zbi,
        target=self.target,
        variants=self.variants,
        build_type=self.build_type,
        images=self.images,
        shards=shards,
        ids=self.ids,
        secret_specs=self.secret_specs
    )

  @property
  def target(self):
    """The build target for this build."""
    return self._target

  @property
  def variants(self):
    """The variants for this build."""
    return self._variants

  @property
  def build_type(self):
    """The build type for this build."""
    return self._build_type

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
  def secret_specs(self):
    return self._fuchsia_build_dir.join('secret_specs')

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
  def board(self):
    """The board for this build."""
    return self._board

  @property
  def product(self):
    """The product for this build."""
    return self._product

  @property
  def symbolize_tool(self):
    """The path to the symbolize tool."""
    return self.checkout_root.join('zircon', 'prebuilt', 'downloads',
                                   'symbolize')

  @property
  def llvm_symbolizer(self):
    """The path to the llvm_symbolizer tool."""
    return self.checkout_root.join('zircon', 'prebuilt', 'downloads', 'clang',
                                   'bin', 'llvm-symbolizer')

  @property
  def llvm_profdata(self):
    """The path to the llvm_profdata tool."""
    return self.checkout_root.join('zircon', 'prebuilt', 'downloads', 'clang',
                                   'bin', 'llvm-profdata')

  @property
  def llvm_cov(self):
    """The path to the llvm_cov tool."""
    return self.checkout_root.join('zircon', 'prebuilt', 'downloads', 'clang',
                                   'bin', 'llvm-cov')
  @property
  def zbi(self):
    """The path to the zbi tool."""
    return self.zircon_build_dir.join('tools', 'zbi')

  @property
  def minfs(self):
    """The path to the minfs tool."""
    return self.zircon_build_dir.join('tools', 'minfs')

  @property
  def fvm_tool(self):
    """The path to the fvm tool."""
    return self.zircon_build_dir.join('tools', 'fvm')

  @property
  def storage_full(self):
    """The storage-full image (fvm.blk) produced by the build."""
    if self._storage_full:
      return self._storage_full
    elif STORAGE_FULL not in self.images:
      return None
    path = self.fuchsia_build_dir.join(self.images[STORAGE_FULL]['path'])
    self._storage_full = FvmImage(self._api, path, self.fvm_tool)
    return self._storage_full

  @property
  def storage_sparse(self):
    """The storage-sparse image (fvm.sparse.blk) produced by the build."""
    if self._storage_sparse:
      return self._storage_sparse
    elif STORAGE_SPARSE not in self.images:
      return None
    path = self.fuchsia_build_dir.join(self.images[STORAGE_SPARSE]['path'])
    self._storage_sparse = FvmImage(self._api, path, self.fvm_tool)
    return self._storage_sparse

  def check_storage_sparse_size(self):
    """Checks that the storage-sparse image size is less than the maximum allowed

    Raises:
      StepFailure if the size exceeds the maximum.
    """
    if not self.storage_sparse:
      return

    with self._api.step.nest('check storage-sparse size') as size_step:
      if self._max_storage_sparse_size < 0:
        max_storage_sparse_size_file = self.fuchsia_build_dir.join(MAX_STORAGE_SPARSE_FILENAME)
        self._max_storage_sparse_size = int(
              self._api.file.read_text(
                  'read max size',
                  source=max_storage_sparse_size_file,
                  test_data='1000',
              ),
        )

      size = self.storage_sparse.required_size
      max_size = self._max_storage_sparse_size
      size_step.presentation.step_text = 'size, max = %s, %s' % (
          size, max_size,
      )
      if size > max_size > 0:
          size_step.presentation.status = self._api.step.FAILURE
          raise self._api.step.StepFailure(
            'storage-sparse too large; was %d, but must be less than %d' % (
                size, max_size
            )
          )



  def upload_results(self, gcs_bucket, repo, build_id=None):
    """Upload build results to a given GCS bucket."""
    assert gcs_bucket
    with self._api.step.nest('upload build results'):
      self._api.build._upload_build_results(self, gcs_bucket, build_id)
      self._api.build._upload_package_snapshot(self, gcs_bucket, repo, build_id)


class FuchsiaBuildApi(recipe_api.RecipeApi):
  """APIs for building Fuchsia."""

  FuchsiaBuildResults = FuchsiaBuildResults
  HOST_TESTS_NINJA_TARGET = 'HOST_TESTS_NINJA_TARGET'

  def __init__(self, clang_toolchain, target, build_type, packages, universe_packages,
               variants,
               gn_args, ninja_targets, board, product, zircon_args, run_tests,
               include_breakpad_symbols, include_symbol_archive, run_host_tests,
               debug_symbol_bucket, environment_tags, *args, **kwargs):
    super(FuchsiaBuildApi, self).__init__(*args, **kwargs)
    self._clang_toolchain = clang_toolchain
    self._target = target
    self._build_type = build_type
    self._packages = packages
    self._universe_packages = universe_packages
    self._variants = variants
    self._gn_args = gn_args
    self._ninja_targets = ninja_targets
    self._board = board
    self._product = product
    self._zircon_args = zircon_args
    self._include_breakpad_symbols = include_breakpad_symbols
    self._include_symbol_archive = include_symbol_archive
    self._run_host_tests = run_host_tests
    self._run_tests = run_tests
    self._debug_symbol_bucket = debug_symbol_bucket
    self._environment_tags = environment_tags

  @property
  def variants(self):
    return self._variants

  @property
  def environment_tags(self):
    return self._environment_tags

  @property
  def build_type(self):
    return self._build_type

  @property
  def results_dir_on_host(self):
    """The directory on host to which host and target test results will be written.

    Target test results will be copied over to this location and host test
    results will be written here. Host and target tests on should write to
    separate subdirectories so as not to collide.
    """
    return self.m.path['cleanup'].join('test_results')

  @property
  def run_host_tests(self):
    return self._run_host_tests

  @property
  def run_tests(self):
    return self._run_tests

  @property
  def debug_symbol_bucket(self):
    """The GCS bucket to upload debug symbols"""
    return self._debug_symbol_bucket

  def __call__(self, checkout, collect_build_metrics, build_images=True):
    """Builds Fuchsia from a Jiri checkout

    Args:
      checkout (CheckoutApi.CheckoutResults): The Fuchsia checkout.
      collect_build_metrics (bool): Whether to upload build metrics to cloud
        storage.
      build_images (bool): Whether to build images need to boot and test Fuchsia.

    Returns:
      A FuchsiaBuildResults, representing the build.
    """
    archives_to_build = []
    # If we are not building images, then we need not build package-related
    # targets.
    if build_images:
      archives_to_build.extend(['archive', 'package-archive'])
    if self._include_breakpad_symbols:
      archives_to_build.append('breakpad-symbol-archive')
    if self._include_symbol_archive:
      archives_to_build.append('symbol-archive')

    build_dir = self.m.path['start_dir'].join('out')

    # This tells the build module to calculate the ninja targets itself.
    # See INTK-910 for context.
    # TODO(IN-825): Delete this code path.
    ninja_targets = self._ninja_targets
    if self.run_host_tests:
      ninja_targets = (self.HOST_TESTS_NINJA_TARGET,)

    build = self.with_options(
        build_dir=build_dir,
        checkout=checkout,
        target=self._target,
        build_type=self._build_type,
        packages=self._packages,
        universe_packages=self._universe_packages,
        variants=self._variants,
        gn_args=self._gn_args,
        ninja_targets=list(ninja_targets),
        board=self._board,
        product=self._product,
        zircon_args=self._zircon_args,
        collect_build_metrics=collect_build_metrics,
        build_images=build_images,
        archives_to_build=tuple(archives_to_build),
    )

    return build

  def with_options(self,
                   build_dir,
                   checkout,
                   target,
                   build_type,
                   packages,
                   universe_packages=[],
                   variants=(),
                   gn_args=None,
                   ninja_targets=(),
                   board=None,
                   product=None,
                   zircon_args=None,
                   collect_build_metrics=False,
                   build_images=True,
                   archives_to_build=()):
    """Builds Fuchsia from a Jiri checkout.

    Args:
      checkout (CheckoutResult): The Fuchsia checkout result.
      target (str): The build target, see TARGETS for allowed targets
      build_type (str): One of the build types in BUILD_TYPES
      packages (sequence[str]): A sequence of packages to pass to GN to build
      universe_packages (sequence[str]): A sequence of packages to pass to GN
        to build and add to the set of 'universe" packages
      variants (sequence[str]): A sequence of build variant selectors to pass
        to GN in `select_variant`
      gn_args (sequence[str]): Additional arguments to pass to GN
      ninja_targets (sequence[str]): Additional target args to pass to ninja
      board (str): A board to pass to GN to build
      product (str): A product to pass to GN to build
      zircon_args (sequence[str]): A sequence of Make arguments to pass when
        building zircon.
      collect_build_metrics (bool): Whether to collect build metrics.
      build_images (bool): Whether to build the basic images needed to boot
        and test on fuchsia.
      archives_to_build (seq(str)): A tuple of canonical names of archives to
        build.

    Returns:
      A FuchsiaBuildResults, representing the recently completed build.
    """
    assert target in TARGETS
    assert build_type in BUILD_TYPES
    assert all(archive in ARCHIVES for archive in archives_to_build)

    if checkout.checkout_snapshot:
      # Special handling for release snapshots
      with self.m.step.nest('get build_info_version'):
        # In the case of releases, the snapshot file is produced by a commit
        # with a well defined message format. If we can extract the release
        # name, we pass it into to the build as the version string.
        snapshot_dir = self.m.path.dirname(checkout.snapshot_file)
        with self.m.context(cwd=self.m.path.abs_to_path(snapshot_dir)):
          commit_msg = self.m.git.get_commit_message(
              step_test_data=
              lambda: self.m.raw_io.test_api.stream_output('[release] 19700101_00_RC07\nother stuff')
          )
        match = re.match(self.m.release.COMMIT_MESSAGE_PATTERN, commit_msg)
        if match:
          gn_args.append(
              'build_info_version="%s"' % match.group('candidate_name'))
      # Parse product & board out of their paths
      if product:
        product_base = os.path.splitext(os.path.basename(product))[0]
        gn_args.append(
          'build_info_product="%s"' % product_base)
      if board:
        board_base = os.path.splitext(os.path.basename(board))[0]
        gn_args.append(
          'build_info_board="%s"' % board_base)

    build = self.FuchsiaBuildResults(
        api=self.m,
        target=target,
        variants=variants,
        build_type=build_type,
        fuchsia_build_dir=build_dir.join(target),
        checkout_root=checkout.root_dir,
        board=board,
        product=product,
    )

    # We need to modify the arguments when setting up toolchain so make a copy.
    zircon_args = zircon_args[:] if zircon_args else []
    gn_args = gn_args[:] if gn_args else []

    goma_context, goma_jobs = self._setup_toolchain(zircon_args, gn_args)

    with self.m.step.nest('build'):
      with goma_context():
        self._build_zircon(build_dir, target, variants, zircon_args, goma_jobs,
                           checkout.root_dir)
        self._with_options(
            build=build,
            build_type=build_type,
            packages=packages,
            universe_packages=universe_packages,
            variants=variants,
            gn_args=gn_args,
            ninja_targets=list(ninja_targets),
            board=board,
            product=product,
            collect_build_metrics=collect_build_metrics,
            build_images=build_images,
            archives_to_build=archives_to_build,
            jobs=goma_jobs,
        )
    return build

  def _setup_toolchain(self, zircon_args, gn_args):
    if self._clang_toolchain:
      with self.m.step.nest('clang_toolchain'), self.m.context(
          infra_steps=True):
        clang_instance = self._clang_toolchain['instance']
        clang_dir = self.m.path.mkdtemp('clang')

        def cipd():
          pkgs = self.m.cipd.EnsureFile()
          pkgs.add_package('fuchsia/clang/${platform}', clang_instance)
          self.m.cipd.ensure(clang_dir, pkgs)

        def isolated():
          self.m.isolated.download(
              'download', isolated_hash=clang_instance, output_dir=clang_dir)

        {
            'cipd': cipd,
            'isolated': isolated,
        }[self._clang_toolchain['type']]()

        zircon_args.append('clang_tool_dir="%s"' % clang_dir.join('bin'))
        gn_args.append('clang_prefix="%s"' % clang_dir.join('bin'))

      @contextmanager
      def goma_context():
        yield

      return goma_context, self.m.platform.cpu_count
    else:
      self.m.goma.ensure_goma()

      zircon_args.append('GOMACC=%s' % self.m.goma.goma_dir.join('gomacc'))
      gn_args.extend(['use_goma=true', 'goma_dir="%s"' % self.m.goma.goma_dir]),

      return self.m.goma.build_with_goma, self.m.goma.jobs

  def _build_zircon(self, out_dir, target, variants, zircon_args, jobs,
                    checkout_root):
    """Builds zircon for the specified target."""
    cmd = [
        checkout_root.join('scripts', 'build-zircon.sh'),
        '-v',  # level one verbosity
        '-t',
        target,
        '-o',
        out_dir.join('build-zircon'),
    ]
    if variants:
      for variant, switch in VARIANTS_ZIRCON:
        if variant in variants:
          cmd.append(switch)
    cmd.extend(['-j', jobs])
    if zircon_args:
      cmd.extend(zircon_args)
    self.m.step('zircon', cmd)

  def _with_options(self, build, build_type, packages, universe_packages,
                    variants, gn_args, ninja_targets, board, product,
                    collect_build_metrics, build_images, archives_to_build,
                    jobs):
    """Builds fuchsia given a FuchsiaBuildResults and other GN options."""
    with self.m.step.nest('build fuchsia'):
      # Set the path to GN and Ninja executables since they are not installed from CIPD.
      self.m.gn.set_path(build.checkout_root.join('buildtools', 'gn'))
      self.m.ninja.set_path(build.checkout_root.join('buildtools', 'ninja'))

      fuchsia_gn_args = self._prepare_gn_args(
          board=board,
          build_type=build_type,
          is_debug=build_type == 'debug',
          packages=packages,
          universe_packages=universe_packages,
          product=product,
          target=build.target,
          variants=variants,
      ) + list(gn_args)

      full_gn_args = [
          build.fuchsia_build_dir,
          '--check',
          '--args=%s' % ' '.join(fuchsia_gn_args),
      ]

      if collect_build_metrics:
        tracelog_path = str(self.m.path['cleanup'].join('gn_trace.json'))
        full_gn_args.append('--tracelog=%s' % tracelog_path)

      self.m.gn('gen', *full_gn_args)

      # See INTK-910 for context.
      # TODO(IN-825): Delete this code path.
      if (len(ninja_targets) == 1 and
          ninja_targets[0] == FuchsiaBuildApi.HOST_TESTS_NINJA_TARGET):
        step_result = self.m.gn(
            'ls', build.fuchsia_build_dir, '--type=executable', '--as=output',
            '//*(//build/toolchain:host_x64)',
            name='ls host executables', stdout=self.m.raw_io.output())
        ninja_targets = step_result.stdout.strip().splitlines()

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
            image.get('bootserver_pave', []) or  # used to pave
            image.get('bootserver_netboot', []) or  # used to netboot
            name in ['qemu-kernel', STORAGE_FULL]  # used for qemu
        )
        include_image = build_images and used_for_testing

        include_archive = name in archives_to_build and type == 'tgz'

        if include_image or include_archive:
          ninja_targets.append(path)
          if include_image:
            build.images[name] = image
          else:
            full_path = self.m.path.abs_to_path(
                self.m.path.abspath(build.fuchsia_build_dir.join(path)))
            build.archives[name] = full_path

      # ids.txt is needed for symbolization.
      if build_images:
        ninja_targets.append('ids.txt')
        ninja_targets.append('build/images:system_snapshot')

      # TODO(IN-882): Once the following two archives are added to images.json,
      # the following logic will happen automatically in the above for-loop.
      if 'package-archive' in archives_to_build:
        ninja_targets.append('build/gn:package_archive')
        build.archives['package-archive'] = (
            build.fuchsia_build_dir.join('packages.tar.gz'))

      if 'breakpad-symbol-archive' in archives_to_build:
        ninja_targets.append('build/gn:breakpad_symbols')
        build.archives['breakpad-symbols-archive'] = (
            build.fuchsia_build_dir.join('breakpad_symbols',
                                         'breakpad_symbols.tar.gz'))

      test_spec_manifest = self.m.json.read(
          'read test spec manifest',
          build.fuchsia_build_dir.join(TESTS_JSON),
          step_test_data=lambda: self.test_api.mock_test_spec_manifest(),
      ).json.output
      # TODO(IN-819): While some tests cannot yet contribute test spec metadata,
      # we build any host tests among them as if they were in tests.json.
      pseudo_test_spec_manifest = self.m.json.read(
          'read pseudo test spec manifest',
          build.fuchsia_build_dir.join(PSEUDO_TESTS_JSON),
          step_test_data=lambda: self.m.json.test_api.output([]),
      ).json.output
      test_spec_manifest.extend(pseudo_test_spec_manifest)

      for test_spec in test_spec_manifest:
        test = self.m.testsharder.Test.from_jsonish(test_spec['test'])
        if test.os != 'fuchsia':
          ninja_targets.append(test.path)

      zircon_ninja = self.m.json.read(
          'read zircon ninja instructions',
          build.fuchsia_build_dir.join(ZIRCON_JSON),
          step_test_data=lambda: self.test_api.mock_zircon_instructions(
              build.target, '../build-zircon')).json.output
      build._zircon_build_dir = self.m.path.abs_to_path(self.m.path.realpath(
          build.fuchsia_build_dir.join(zircon_ninja['dir'])))

      with self.m.step.nest('ninja'):
        self.m.ninja(
            step_name='zircon',
            build_dir=build.zircon_build_dir,
            targets=zircon_ninja['targets'],
            job_count=jobs,
        )
        self.m.ninja(
            step_name='fuchsia',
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
            self.m.path.abspath(build.fuchsia_build_dir.join(image['path'])))
        if build.zircon_build_dir.is_parent_of(current_path):
          filename = self.m.path.basename(current_path)
          new_filename = '%s-created_by_recipe%s' % (os.path.splitext(filename))
          new_path = build.fuchsia_build_dir.join(new_filename)
          self.m.file.copy('copy %s to fuchsia build dir' % name, current_path,
                           new_path)
          build.images[name]['path'] = new_filename

      # The build produces an fvm.blk that is just big enough to fit its inputs.
      # In a small number of cases, there is not enough padding for tests to run
      # (on QEMU) and we see failures as a result. We guard against this by
      # doubling the amount of free space.
      # Note that this image is only used by QEMU and that no host side disk
      # blocks are allocated right away, so the operation is cheap regardless of
      # the size we extend to.
      if build.storage_full:
        build.storage_full.extend(2)

  def _upload_build_results(self, build_results, gcs_bucket, build_id):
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
      self.m.gsutil.upload_file_to_gcs(
        path=path,
        bucket=gcs_bucket,
        build_id=build_id,
      )
    # Upload build metrics.
    self._upload_tracing_data(build_results, gcs_bucket, build_id)
    self._run_bloaty(build_results, gcs_bucket, build_id)
    self._upload_storage_sparse_size(build_results)
    # TODO(IN-1093): Only attempt to upload debug symbols on GCE bots running Linux.
    if self.m.platform.is_linux:
      self._upload_debug_symbols(build_results)

  def _upload_debug_symbols(self, build_results):
    if not self.m.path.exists(build_results.ids):
      return
    with self.m.step.nest('ensure upload_debug_symbols'):
      with self.m.context(infra_steps=True):
        pkgs = self.m.cipd.EnsureFile()
        pkgs.add_package('fuchsia/tools/upload_debug_symbols/${platform}', UPLOAD_DEBUG_SYMBOLS_CIPD_VERSION)
        cipd_dir = self.m.path['start_dir'].join('cipd', 'upload_debug_symbols')
        self.m.cipd.ensure(cipd_dir, pkgs)
        upload_debug_symbols_tool = cipd_dir.join('upload_debug_symbols')
    #TODO(tonglisayhi): change the upload_debug_symbol go tool to accept skewer-case args
    cmd = [upload_debug_symbols_tool,
           '-bucket=' + self.debug_symbol_bucket,
           '-idsFilePath=' + str(build_results.ids)]
    self.m.step('upload debug symbols', cmd)


  def _upload_package_snapshot(self, build_results, gcs_bucket, repo, build_id):
    assert gcs_bucket
    snapshot_path = build_results.fuchsia_build_dir.join(
        'obj', 'build', 'images', 'system.snapshot')
    if not self.m.path.exists(snapshot_path):
      return

    # Upload a new table row for the system snapshot data generated during this build
    snapshot = self.m.file.read_raw('read package snapshot file', snapshot_path)
    build_packages_entry = {
        'build_id': self.m.buildbucket.build.id,
        'snapshot': snapshot,
    }

    build_packages_entry_file = self.m.path['tmp_base'].join(
        'system.snapshot.json')

    self.m.step(
        'write build_packages_entry_file',
        ['cat', self.m.json.input(build_packages_entry)],
        stdout=self.m.raw_io.output(leak_to=build_packages_entry_file))

    self.m.gsutil.upload_file_to_gcs(
        path=build_packages_entry_file,
        bucket=gcs_bucket,
        build_id=build_id,
    )

    # Upload a new table row describing this particular build. Other tables' rows
    # are linked into this table using the build id as a foreign key.
    builds_entry = {
        'bucket': self.m.buildbucket.bucket_v1,
        'builder': self.m.buildbucket.builder_name,
        'build_id': self.m.buildbucket.build.id,
        'gitiles_commit': [self.m.buildbucket.gitiles_commit.id],
        'datetime': str(self.m.buildbucket.build.create_time.ToDatetime()),
        'start_time': str(self.m.buildbucket.build.start_time.ToDatetime()),
        'repo': repo,
        'arch': build_results.target,
        'product': build_results.product,
        'board': build_results.board,
        'channel': [''],
    }

    self.m.bqupload.insert(
        step_name='add table row: %s/%s/builds_beta' %
        (BIGQUERY_PROJECT, BIGQUERY_ARTIFACTS_DATASET),
        project=BIGQUERY_PROJECT,
        dataset=BIGQUERY_ARTIFACTS_DATASET,
        table='builds_beta',
        data_file=self.m.json.input(builds_entry),
    )

  def _run_bloaty(self, build_results, gcs_bucket, build_id):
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
    self.m.gsutil.upload_file_to_gcs(
      path=bloaty_file,
      bucket=gcs_bucket,
      build_id=build_id,
    )

  def _upload_storage_sparse_size(self, build_results):
    """Calculates the storage-sparse size and uploads it to BigQuery.

    The upload also includes metadata about this build so that the data can
    be used to create a self-contained BigQuery table. See INTK-709 for context.
    """
    if not build_results.storage_sparse:
      return
    size_data = {
        'builder_name':
            self.m.buildbucket.builder_name,
        # This field is set to a string in the BQ table schema because it's just
        # an opaque ID. The conversion from int to string that happens on the
        # BigQuery side is not what we want, so convert here.
        'build_id':
            str(self.m.buildbucket.build.id),
        'build_create_time_seconds':
            self.m.buildbucket.build.create_time.seconds,
        'gitiles_commit_host':
            self.m.buildbucket.gitiles_commit.host,
        'gitiles_commit_id':
            self.m.buildbucket.gitiles_commit.id,
        'gitiles_commit_project':
            self.m.buildbucket.gitiles_commit.project,
        'image_name':
            STORAGE_SPARSE,
        'image_size':
            build_results.storage_sparse.required_size,
    }
    size_path = self.m.path['cleanup'].join('storage_sparse_size.json')
    self.m.file.write_raw('write storage-sparse size', size_path,
                          self.m.json.dumps(size_data))
    self.m.bqupload.insert('upload storage-sparse size', 'fuchsia-infra',
                           'fuchsia_build', 'fvm_size', size_path)

  def _upload_tracing_data(self, build_results, gcs_bucket, build_id):
    """Uploads GN and ninja tracing results for this build to GCS"""
    # Only upload if the bucket is specified.
    gn_data = self._extract_gn_tracing_data(build_results)
    ninja_data = self._extract_ninja_tracing_data(build_results)
    self.m.gsutil.upload_file_to_gcs(
      path=gn_data,
      bucket=gcs_bucket,
      build_id=build_id,
    )
    self.m.gsutil.upload_file_to_gcs(
      path=ninja_data,
      bucket=gcs_bucket,
      build_id=build_id,
    )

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
    return self._trace2html('ninja trace2html', trace, html,
                            build_results.checkout_root)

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
        script=checkout_root.join('third_party', 'catapult', 'tracing', 'bin',
                                  'trace2html'),
        args=['--output', html, trace])
    return html

  def _prepare_gn_args(self,
                       target,
                       is_debug=False,
                       board=None,
                       build_type=None,
                       packages=(),
                       universe_packages=(),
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

    if product:
      args.append('import("//%s") ' % product)

    if packages:
      base_package_labels_format = 'base_package_labels=[%s]'
      # if product is set, append to base_package_labels.
      if product:
        base_package_labels_format = 'base_package_labels+=[%s]'

      args.append(
          base_package_labels_format % ','.join(
              '"%s"' % pkg for pkg in packages))

    if universe_packages:
      universe_package_labels_format = 'universe_package_labels=[%s]'
      # if product is set, append to universe_package_labels.
      if product:
        universe_package_labels_format = 'universe_package_labels+=[%s]'

      args.append(
          universe_package_labels_format % ','.join(
              '"%s"' % pkg for pkg in universe_packages))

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
      args.append('select_variant=[%s]' % ','.join([
          '%s' % v if re.match('^{.*}$', v) else '"%s"' % v for v in variants
      ]))

    return args

  # TODO(IN-825): Delete this method once host-side tests are run only in shards alone.
  def test_on_host(self, build):
    """Tests a Fuchsia build from the host machine.

    Args:
      build (FuchsiaBuildResults): The Fuchsia build to test.

    Returns:
      A FuchsiaTestResults representing the completed test.
    """
    runtests = build.zircon_build_dir.join('tools', 'runtests')
    host_test_dir = build.fuchsia_build_dir.join('host_tests')

    tests_json_test_data = [
        {
            'test': {
                'os': 'linux',
                'name': 'a',
                'location': 'host_x64/a',
            },
            'environments': [
                {
                  'dimensions': {
                    'os': 'Linux',
                  },
                }
            ],
        }
    ]
    pseudo_tests_json_test_data = [
        {
            'test': {
                'os': 'linux',
                'location': 'host_x64/b',
            },
        },
    ]
    test_specs = self.m.file.read_json(
        'read test specs',
        build.fuchsia_build_dir.join('tests.json'),
        test_data=tests_json_test_data)
    pseudo_test_specs = self.m.file.read_json(
        'read pseudo test specs',
        build.fuchsia_build_dir.join(PSEUDO_TESTS_JSON),
        test_data=pseudo_tests_json_test_data)
    test_specs.extend(pseudo_test_specs)

    with self.m.step.nest('copy'):
      self.m.file.ensure_directory('ensure host_tests dir', host_test_dir)
      for test_spec in test_specs:
        test = test_spec.get('test', {})
        envs = test_spec.get('environments', [])
        is_host_test = test['os'] in ['linux', 'mac']
        # envs is empty if the test is coming from 'pseudo_tests.json', in
        # which case this signifies the test targets linux or mac.
        targets_linux_or_mac = (not envs) or (
            len(envs) == 1 and
            envs[0].get('dimensions', {}).get('os') in ['Linux', 'Mac']
        )
        if is_host_test and targets_linux_or_mac:
          self.m.file.copy(
              test['location'],
              build.fuchsia_build_dir.join(test['location']),
              host_test_dir)

    # Write test results to the 'host' subdirectory of |results_dir_on_host|
    # so as not to collide with target test results.
    test_results_dir = self.results_dir_on_host.join('host')

    # The following executes a script that (1) sets sanitizer-related environment
    # variables, given a path to the clang pre-built binaries as its first
    # argument, and then (2) executes the remaining arguments as an appended
    # command.
    host_platform = HOST_PLATFORMS[self.m.platform.arch][self.m.platform.bits]
    set_vars_and_run_cmd = [
        build.checkout_root.join('build', 'gn_run_binary.sh'),
        build.checkout_root.join(
            'buildtools', '%s-%s' % (self.m.platform.name, host_platform),
            'clang', 'bin'),
    ]

    # Allow the runtests invocation to fail without resulting in a step failure.
    # The relevant, individual test failures will be reported during the
    # processing of summary.json - and an early step failure will prevent this.
    self.m.step(
        'run host tests',
        set_vars_and_run_cmd + [
            runtests,
            '-o',
            self.m.raw_io.output_dir(leak_to=test_results_dir),
            host_test_dir,
        ],
        ok_ret='any')

    # Extract test results.
    test_results_map = self.m.step.active_result.raw_io.output_dir
    with self.m.step.nest('host test results'):
      test_results = self.m.testing.FuchsiaTestResults(
          env_name="%s-%s" % (self.m.platform.name, self.m.platform.bits),
          results_dir=test_results_dir,
          zircon_kernel_log=None,  # We did not run tests on target.
          outputs=test_results_map,
          api=self.m,
      )
      self.m.testing.analyze_test_results(test_results)
      return test_results
