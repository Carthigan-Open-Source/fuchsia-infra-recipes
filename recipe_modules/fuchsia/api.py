# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from contextlib import contextmanager

from recipe_engine import recipe_api

import collections
import os
import re
import pipes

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
    'archive', # Images and scripts for paving/netbooting.
    'package-archive', # Package metadata, blobs, and tools.
    'symbol-archive', # Metadata for symbolization.
    'breakpad-symbol-archive', # Breakpad symbols.
]

# The PCI address to use for the block device to contain test results.
TEST_FS_PCI_ADDR = '06.0'

# How long to wait (in seconds) before killing the test swarming task if there's
# no output being produced.
TEST_IO_TIMEOUT_SECS = 180

# The path in the BootFS manifest that we want runcmds to show up at.
RUNCMDS_BOOTFS_PATH = 'infra/runcmds'

# (variant_name, switch) mapping Fuchsia GN variant names (as used in the
# variant property) to build-zircon.sh switches.
VARIANTS_ZIRCON = [
    ('host_asan', '-H'),
    # TODO(ZX-2197): Don't build Zircon with ASan when building Fuchsia
    # with ASan due to linking problems.  Long run, unclear whether we
    # want to enable ASan in Zircon pieces on Fuchsia ASan bots.
    #('asan', '-A'),
]


# Please use led to test zircon and fuchsia recipe runs when updating this pin.
BOTANIST_CIPD_VERSION = 'git_revision:7b3bb08ce0a70cb99995fb9c3d9e42990d034ffe'


# Name of BigQuery project and table for uploading artifacts.
BIGQUERY_PROJECT='fuchsia-infra'
BIGQUERY_ARTIFACTS_DATASET='artifacts'

class FuchsiaBuildResults(object):
  """Represents a completed build of Fuchsia."""

  def __init__(self, api, target, zircon_build_dir, fuchsia_build_dir,
               checkout_root, board, product):
    assert target in TARGETS
    self._api = api
    self._zircon_build_dir = zircon_build_dir
    self._fuchsia_build_dir = fuchsia_build_dir
    self._target = target
    self._images = {}
    self._archives = {}
    self._checkout_root = checkout_root
    self._board=board
    self._product=product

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
  def board(self):
    """The build target for this build."""
    return self._board

  @property
  def product(self):
    """The build target for this build."""
    return self._product

  @property
  def checkout_root(self):
    """The Fuchsia checkout root."""
    return self._checkout_root

  def upload_results(self, gcs_bucket, repo):
    """Upload build results to a given GCS bucket."""
    assert gcs_bucket
    with self._api.step.nest('upload build results'):
      self._api.fuchsia._upload_build_results(self, gcs_bucket)
      self._api.fuchsia._upload_package_snapshot(self, repo)

class FuchsiaTestResults(object):
  """Represents the result of testing of a Fuchsia build."""

  # Constants representing the result of running a test. These enumerate the
  # values of the 'results' field of the entries in the summary.json file
  # obtained from the target device.
  _TEST_RESULT_PASS = 'PASS'
  _TEST_RESULT_FAIL = 'FAIL'

  def __init__(self, name, build_dir, results_dir, zircon_kernel_log,
               outputs, api, checkout_root, symbolizer_output=None):
    self._name = name
    self._build_dir = build_dir
    self._results_dir = results_dir
    self._zircon_kernel_log = zircon_kernel_log
    self._outputs = outputs
    self._api = api
    self._symbolizer_output = symbolizer_output
    self._checkout_root = checkout_root

    # Default to empty values if the summary file is missing.
    if 'summary.json' in outputs:
      # Cache the summary file if present.
      self._raw_summary = outputs['summary.json']
      # TODO(kjharland): Raise explicit step failure when parsing fails so
      # that it's clear that the summary file is malformed.
      self._summary = api.json.loads(outputs['summary.json'])
      api.fuchsia._analyze_test_results(self)
    else:
      self._raw_summary = ''
      self._summary = {}

  @property
  def name(self):
    """The unique name for this set of test results."""
    return self._name

  @property
  def build_dir(self):
    """A path to the build directory for symbolization artifacts."""
    return self._build_dir

  @property
  def results_dir(self):
    """A path to the directory that contains test results."""
    return self._results_dir

  @property
  def outputs(self):
    """A dict that maps test outputs to their contents.

    The output paths are relative paths to files containing stdout+stderr data
    and the values are strings containing those contents.
    """
    return self._outputs

  @property
  def raw_summary(self):
    """The raw contents of the JSON summary file or "" if missing."""
    return self._raw_summary

  @property
  def summary(self):
    """The parsed summary file as a Dict or {} if missing."""
    return self._summary

  @property
  def passed_test_outputs(self):
    """All entries in |self.outputs| for tests that passed."""
    return self._filter_outputs_by_test_result(self._TEST_RESULT_PASS)

  @property
  def failed_test_outputs(self):
    """All entries in |self.outputs| for tests that failed."""
    return self._filter_outputs_by_test_result(self._TEST_RESULT_FAIL)

  @property
  def checkout_root(self):
    """The Fuchsia checkout root."""
    return self._checkout_root

  def _filter_outputs_by_test_result(self, result):
    """Returns all entries in |self.outputs| whose result is |result|.

    Args:
      result (String): one of the _TEST_RESULT_* constants from this class.

    Returns:
      A dict whose keys are paths to the files containing each test's
      stderr+stdout data and whose values are strings containing those
      contents.
    """
    matches = collections.OrderedDict()
    # TODO(kjharland): Sort test names first.
    for test in self.summary.get('tests', ()):
      if test['result'] == result:
        # By convention we use the full path to the test binary as the 'name'
        # field in the summary.  The 'output_file' field is a path to the file
        # containing the stderr+stdout data for the test, and we inline the
        # contents of that file as the value in the returned dict.
        matches[test['name']] = self.outputs[test['output_file']]

    return matches

  def upload_results(self, gcs_bucket, process_coverage_data):
    """Upload select test results (e.g., coverage data) to a given GCS bucket."""
    assert gcs_bucket
    if process_coverage_data:
      assert self._symbolizer_output
      self._api.fuchsia._process_coverage(self, gcs_bucket, self._symbolizer_output)

  def raise_failures(self):
    """Raises a step failure if there were test failures."""
    if not self._summary:
      # Halt with step failure if summary file is missing.
      raise self._api.step.StepFailure(
          'Test summary JSON not found, see kernel log for details')

    failed_tests = self.failed_test_outputs.keys()
    if failed_tests:
      # Halt with a step failure.
      raise self._api.step.StepFailure('Test failure(s): ' + ', '.join(failed_tests))

class FuchsiaApi(recipe_api.RecipeApi):
  """APIs for checking out, building, and testing Fuchsia."""

  FuchsiaTestResults = FuchsiaTestResults

  def __init__(self, fuchsia_properties, *args, **kwargs):
    super(FuchsiaApi, self).__init__(*args, **kwargs)

    self._clang_toolchain = fuchsia_properties.get('clang_toolchain', None)

  def checkout(self,
               path,
               build,
               manifest,
               remote,
               project=None,
               timeout_secs=40 * 60):
    """Uses Jiri to check out a Fuchsia project.

    The root of the checkout is returned via CheckoutResults.root_dir.

    Args:
      path (Path): The Fuchsia checkout root.
      build (buildbucket.build_pb2.Build): A buildbucket build.
      manifest (str): A path to the manifest in the remote (e.g. manifest/minimal)
      remote (str): A URL to the remote repository which Jiri will be pointed at
      project (str): The name of the project
      timeout_secs (int): How long to wait for the checkout to complete
          before failing

    Returns:
      A CheckoutResults containing details of the checkout.
    """
    with self.m.step.nest("checkout"):
      with self.m.context(infra_steps=True):
        is_global_integration = project == 'integration' and 'global' in build.builder.bucket
        self.m.checkout(
            path,
            manifest,
            remote,
            project=project,
            build_input=build.input if build else None,
            timeout_secs=timeout_secs,
            override=not is_global_integration,
        )

        snapshot_file = self.m.path['cleanup'].join('jiri.snapshot')
        self.m.jiri.snapshot(snapshot_file)
        return self.m.checkout.finalize_checkout(path=path,
                                                 snapshot_file=snapshot_file)

  def checkout_snapshot(self,
                        path,
                        repository=None,
                        revision=None,
                        gitiles_commit=None,
                        timeout_secs=20 * 60):
    """Uses Jiri to check out Fuchsia from a Jiri snapshot.

    The root of the checkout is returned via CheckoutResults.root_dir.

    Args:
      path (Path): The Fuchsia checkout root.
      repository (str): A URL to the remote repository containing the snapshot.
        The snapshot should be available at the top-level in a file called
        'snapshot'.
      revision (str): The git revision to check out from the repository.
      gitiles_commit (buildbucket.common_pb2.GitilesCommit): A Gitiles commit.
      timeout_secs (int): How long to wait for the checkout to complete
          before failing.

    Returns:
      A CheckoutResults containing details of the checkout.
    """
    if gitiles_commit:
      repository = repository or 'https://%s/%s' % (
          gitiles_commit.host,
          gitiles_commit.project,
      )
      revision = revision or gitiles_commit.id

    with self.m.context(infra_steps=True):
      snapshot_repo_dir = self.m.path['cleanup'].join('snapshot_repo')

      # Without any patch information, we just want to fetch whatever we're
      # told via repository and revision.
      self.m.git.checkout(
          url=repository,
          ref=revision,
          path=snapshot_repo_dir,
      )

      return self.m.checkout.checkout_snapshot(path=path,
                                               snapshot_repo_dir=snapshot_repo_dir)

  def checkout_patched_snapshot(self,
                                path,
                                gerrit_change,
                                timeout_secs=20 * 60):
    """Uses Jiri to check out Fuchsia from a Jiri snapshot from a Gerrit patch.
    The root of the checkout is returned via CheckoutResults.root_dir.

    Args:
      path (Path): The Fuchsia checkout root.
      gerrit_change (buildbucket.common_pb2.GerritChange): A Gerrit change.
      timeout_secs (int): How long to wait for the checkout to complete
          before failing

    Returns:
      A CheckoutResults containing details of the checkout.
    """
    with self.m.context(infra_steps=True):
      snapshot_repo_dir = self.m.path['cleanup'].join('snapshot_repo')

      # 1) Check out the patch from Gerrit (initializing the repo also).
      # 2) Learn the destination branch for the Gerrit change.
      # 3) Fetch and rebase the patch against the destination branch.
      #
      # Firstly, we want to rebase on top of the upstream branch because when
      # we're testing, we want to test the rebased change to make the tryjob as
      # accurate as possible before submitting.
      #
      # Secondly, we need to fetch the destination branch for a Gerrit change
      # via the Gerrit recipe module because CQ does not provide this
      # information. This is the canonical way in which other Chrome Infra
      # tryjob recipes are able to rebase onto the destination branch.
      self.m.gerrit.ensure_gerrit()
      details = self.m.gerrit.change_details(
          name='get change details',
          change_id='%s~%s' % (gerrit_change.project, gerrit_change.change),
          gerrit_host='https://%s' % gerrit_change.host,
          query_params=["CURRENT_REVISION"],
          test_data=self.m.json.test_api.output({
              'branch': 'master',
              'current_revision': 'a1b2c3',
              'revisions': {
                  'a1b2c3': {
                      'ref': 'refs/changes/00/100/5'
                  }
              }
          }),
      )

      current_revision = details['current_revision']

      self.m.git.checkout(
          url='https://%s/%s' % (gerrit_change.host, gerrit_change.project),
          ref=details['revisions'][current_revision]['ref'],
          path=snapshot_repo_dir,
      )

      with self.m.context(cwd=snapshot_repo_dir):
        git_host = gerrit_change.host
        gs_suffix = '-review.googlesource.com'
        assert git_host.endswith(gs_suffix)
        git_host = '%s.googlesource.com' % git_host[:-len(gs_suffix)]
        self.m.git(
          'fetch',
          'https://%s/%s' % (git_host, gerrit_change.project),
          details['branch'],
        )
        self.m.git('rebase', 'FETCH_HEAD')

      return self.m.checkout.checkout_snapshot(path=path,
                                               snapshot_repo_dir=snapshot_repo_dir)


  def _build_zircon(self, target, variants, zircon_args, jobs, checkout_root):
    """Builds zircon for the specified target."""
    cmd = [
        checkout_root.join('scripts', 'build-zircon.sh'),
        '-v', # level one verbosity
        '-t',
        target,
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
          build.fuchsia_build_dir.join('images.json'),
          step_test_data=lambda: self.test_api.mock_image_manifest(build.target),
      ).json.output

      zedboot_image_manifest = self.m.json.read(
          'read zedboot image manifest',
          build.fuchsia_build_dir.join('zedboot_images.json'),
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
        # TODO(INTK-881): Once the build actually produces this archive directly,
        # update to the appropriate ninja target and output path.
        ninja_targets.append('updates')
        build.archives['package-archive'] = (
            self.m.path['cleanup'].join('packages.tar.gz')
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

  def _setup_toolchain(self, zircon_args, gn_args):
    if self._clang_toolchain:
      with self.m.step.nest('clang_toolchain'), self.m.context(infra_steps=True):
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

        zircon_args.append('CLANG_TOOLCHAIN_PREFIX=%s/' % clang_dir.join('bin'))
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

  def build(self,
            checkout_root,
            target,
            build_type,
            packages,
            variants=(),
            gn_args=None,
            ninja_targets=(),
            board=None,
            product=None,
            zircon_args=None,
            collect_build_metrics=False,
            build_for_testing=False,
            archives_to_build=()):
    """Builds Fuchsia from a Jiri checkout.

    Args:
      checkout_root (Path): The Fuchsia checkout root.
      target (str): The build target, see TARGETS for allowed targets
      build_type (str): One of the build types in BUILD_TYPES
      packages (sequence[str]): A sequence of packages to pass to GN to build
      variants (sequence[str]): A sequence of build variant selectors to pass
        to GN in `select_variant`
      gn_args (sequence[str]): Additional arguments to pass to GN
      ninja_targets (sequence[str]): Additional target args to pass to ninja
      board (str): A board to pass to GN to build
      product (str): A product to pass to GN to build
      zircon_args (sequence[str]): A sequence of Make arguments to pass when
        building zircon.
      collect_build_metrics (bool): Whether to collect build metrics.
      build_for_testing (bool): Whether to build the basic images needed to boot
        and test on fuchsia.
      archives_to_build (seq(str)): A tuple of canonical names of archives to
        build.

    Returns:
      A FuchsiaBuildResults, representing the recently completed build.
    """
    assert target in TARGETS
    assert build_type in BUILD_TYPES
    assert all(archive in ARCHIVES for archive in archives_to_build)

    if build_type == 'debug':
      build_dir = 'debug'
    else:
      build_dir = 'release'
    out_dir = checkout_root.join('out')
    build = FuchsiaBuildResults(
        api=self.m,
        target=target,
        zircon_build_dir=out_dir.join('build-zircon', 'build-%s' % target),
        fuchsia_build_dir=out_dir.join('%s-%s' % (build_dir, target)),
        checkout_root=checkout_root,
        board=board,
        product=product,
    )

    # We need to modify the arguments when setting up toolchain so make a copy.
    zircon_args = zircon_args[:] if zircon_args else []
    gn_args = gn_args[:] if gn_args else []

    goma_context, goma_jobs = self._setup_toolchain(zircon_args, gn_args)

    with self.m.step.nest('build'):
      with goma_context():
        self._build_zircon(target, variants, zircon_args, goma_jobs, checkout_root)
        self._build_fuchsia(
            build=build,
            build_type=build_type,
            packages=packages,
            variants=variants,
            gn_args=gn_args,
            ninja_targets=list(ninja_targets),
            board=board,
            product=product,
            collect_build_metrics=collect_build_metrics,
            build_for_testing=build_for_testing,
            archives_to_build=archives_to_build,
            jobs=goma_jobs,
        )
    self.m.minfs.minfs_path = out_dir.join('build-zircon', 'tools', 'minfs')
    self.m.zbi.zbi_path = out_dir.join('build-zircon', 'tools', 'zbi')

    return build

  def _symbolize(self, build_dir, data, checkout_root, json_output=None):
    """Invokes zircon's symbolization script to symbolize the given data."""
    downloads_dir = checkout_root.join('zircon', 'prebuilt',
                                                  'downloads')
    symbolize_cmd = [
        downloads_dir.join('symbolize'),
        '-ids',
        build_dir.join('ids.txt'),
        '-llvm-symbolizer',
        downloads_dir.join('clang', 'bin', 'llvm-symbolizer'),
    ]
    if json_output:
      symbolize_cmd.extend(['-json-output', json_output])
    symbolize_result = self.m.step(
        'symbolize logs',
        symbolize_cmd,
        stdin=self.m.raw_io.input(data=data),
        stdout=self.m.raw_io.output(),
        step_test_data=
        lambda: self.m.raw_io.test_api.stream_output('blah\nblah\n'))
    symbolized_lines = symbolize_result.stdout.splitlines()
    if symbolized_lines:
      symbolize_result.presentation.logs['symbolized logs'] = symbolized_lines

  def _isolate_images(self, build, image_manifest_name, extra_files=()):
    """Isolates a manifest of the images in a build and the images themselves.

    Args:
      build (FuchsiaBuildResults): The result of a fuchsia build.
      image_manifest_name (str): The basename the image manifest to be written
        to the top-level of the fuchsia build directory.
      extra_files (seq[str]): Extra paths in the fuchsia build directory to
        isolated.

    Returns:
      The isolated hash that may be used to reference and download the
      artifacts.
    """
    image_list = build.images.values()
    # TODO(crbug.com/917604): Create in a fresh directory once we can isolate a
    # tree of symlinks.
    image_manifest_path = build.fuchsia_build_dir.join(image_manifest_name)
    image_list_raw = self.m.json.dumps(image_list, indent=2)
    self.m.file.write_raw('write image manifest', image_manifest_path,
                          image_list_raw)
    self.m.step.active_result.presentation.logs[image_manifest_name] = (
        image_list_raw.splitlines()
    )

    isolated = self.m.isolated.isolated(build.fuchsia_build_dir)
    isolated.add_files([
        build.fuchsia_build_dir.join(image['path']) for image in image_list
    ])
    isolated.add_files([image_manifest_path] + list(extra_files))

    return isolated.archive('isolate images')

  @property
  def botanist_version(self):
    """The current version of botanist being used."""
    return BOTANIST_CIPD_VERSION

  @property
  def results_dir_on_target(self):
    """The directory on target to which target test results will be written."""
    return '/tmp/infra-test-output'

  @property
  def results_dir_on_host(self):
    """The directory on host to which host and target test results will be written.

    Target test results will be copied over to this location and host test
    results will be written here. Host and target tests on should write to
    separate subdirectories so as not to collide.
    """
    return self.m.path['cleanup'].join('test_results')

  def test_on_host(self, build):
    """Tests a Fuchsia build from the host machine.

    Args:
      build (FuchsiaBuildResults): The Fuchsia build to test.

    Returns:
      A FuchsiaTestResults representing the completed test.
    """
    runtests = build.zircon_build_dir.join('tools', 'runtests')
    host_test_dir = build.fuchsia_build_dir.join('host_tests')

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
    return FuchsiaTestResults(
        name='host',
        build_dir=build.fuchsia_build_dir,
        results_dir=test_results_dir,
        zircon_kernel_log=None,  # We did not run tests on target.
        outputs=test_results_map,
        api=self.m,
        checkout_root=build.checkout_root,
    )

  def _create_runcmds_script(self, device_type, test_cmds, output_path):
    """Creates a script for running tests on boot."""
    # The device topological path is the toplogical path to the block device
    # which will contain test output.
    device_topological_path = '/dev/sys/pci/00:%s/virtio-block/block' % (
        TEST_FS_PCI_ADDR)

    # Script that mounts the block device to contain test output and runs tests,
    # dropping test output into the block device.
    results_dir = self.results_dir_on_target
    runcmds = [
        'mkdir %s' % results_dir,
    ]
    if device_type == 'QEMU':
      runcmds.extend([
          # Wait until the MinFS test image shows up (max <timeout> ms).
          'waitfor class=block topo=%s timeout=60000' % device_topological_path,
          'mount %s %s' % (device_topological_path, results_dir),
      ] + test_cmds + [
          'umount %s' % results_dir,
          'dm poweroff',
      ])
    else:
      runcmds.extend(test_cmds)
    self.m.file.write_text('write runcmds', output_path, '\n'.join(runcmds))
    self.m.step.active_result.presentation.logs['runcmds'] = runcmds

  def _construct_qemu_task_request(self, task_name, build, test_pool,
                                   timeout_secs, external_network,
                                   secret_bytes):
    """Constructs a Swarming task request which runs Fuchsia tests inside QEMU.

    Expects the build and artifacts to be at the same place they were at
    the end of the build.

    Args:
      build (FuchsiaBuildResults): The Fuchsia build to test.
      test_pool (str): Swarming pool from which the test task will be drawn.
      timeout_secs (int): The amount of seconds to wait for the tests to
        execute before giving up.
      external_network (bool): Whether to give Fuchsia inside QEMU access
        to the external network.
      secret_bytes (str): secret bytes to pass to the QEMU task.

    Returns:
      An api.swarming.TaskRequest representing the swarming task request.
    """
    self.m.swarming.ensure_swarming(version='latest')
    # As part of running tests, we'll send a MinFS image over to another machine
    # which will be declared as a block device in QEMU, at which point
    # Fuchsia will mount it and write test output to. We choose 1G for the
    # MinFS image arbitrarily, as it appears it can hold our test output
    # comfortably without going overboard on size.
    #
    # TODO(crbug.com/917604): Create in a fresh directory once we can isolate a
    # tree of symlinks.
    minfs_image_name = 'output-created_by_recipe.fs'
    minfs_image_path = build.fuchsia_build_dir.join(minfs_image_name)
    self.m.minfs.create(minfs_image_path, '1G', name='create test image')

    image_manifest_name = 'images-%s.json' % task_name
    botanist_cmd = [
      './botanist/botanist',
      'qemu',
      '-qemu-dir', './qemu/bin',
      '-images', image_manifest_name,
      '-arch', build.target,
      '-minfs', minfs_image_name,
      '-pci-addr', TEST_FS_PCI_ADDR,
      '-use-kvm'
    ] # yapf: disable

    if external_network:
      botanist_cmd.append('-enable-networking')

    botanist_cmd.append(
        'zircon.autorun.system=/boot/bin/sh+/boot/%s' % RUNCMDS_BOOTFS_PATH)

    isolated_hash = self._isolate_images(
        build, image_manifest_name, (minfs_image_path,))

    cipd_arch = {
        'arm64': 'arm64',
        'x64': 'amd64',
    }[build.target]

    dimension_cpu = {
        'arm64': 'arm64',
        'x64': 'x86-64',
    }[build.target]

    return self.m.swarming.task_request(
        name=task_name,
        cmd=botanist_cmd,
        isolated=isolated_hash,
        dimensions={
            'pool': test_pool,
            'os': 'Debian',
            'cpu': dimension_cpu,
            'kvm': '1',
        },
        io_timeout_secs=TEST_IO_TIMEOUT_SECS,
        hard_timeout_secs=timeout_secs,
        secret_bytes=secret_bytes,
        outputs=[minfs_image_name],
        cipd_packages=[
            ('qemu', 'fuchsia/qemu/linux-%s' % cipd_arch, 'latest'),
            ('botanist', 'fuchsia/tools/botanist/linux-%s' % cipd_arch,
             self.botanist_version),
        ],
    )

  def _construct_device_task_request(self, task_name, device_type, build,
                                     test_pool, pave, timeout_secs,
                                     extra_dimensions={}, host_cmd=[]):
    """Constructs a Swarming task request to run Fuchsia tests on a device.

    Expects the build and artifacts to be at the same place they were at
    the end of the build.

    Args:
      build (FuchsiaBuildResults): The Fuchsia build to test.
      test_pool (str): Swarming pool from which the test task will be drawn.
      pave (bool): Whether or not the build artifacts should be paved.
      timeout_secs (int): The amount of seconds to wait for the tests to
        execute before giving up.
      extra_dimensions (dict): Additional dimensions for swarming allocation
      host_cmd (List(string)): Command to run on host after paving

    Returns:
      An api.swarming.TaskRequest representing the swarming task request.
    """
    # TODO(BLD-253): images in doc string should point to the schema once there is one.
    # TODO(IN-831): Remove "extra_dimensions" and "host_cmd" once ACTS is migrated to
    #               use standard host-target-interation test infra

    self.m.swarming.ensure_swarming(version='latest')

    # Construct the botanist command.
    image_manifest_name = 'images-%s.json' % task_name
    output_archive_name = 'out.tar'
    botanist_cmd = [
      './botanist/botanist',
      'zedboot',
      '-properties', '/etc/botanist/config.json',
      '-images', image_manifest_name,
      '-results-dir', self.results_dir_on_target,
      '-out', output_archive_name,
    ] # yapf: disable

    cipd_packages=[
        ('botanist', 'fuchsia/tools/botanist/linux-amd64', self.botanist_version),
    ]
    if build.target == 'arm64':
      botanist_cmd.extend(['-fastboot', './fastboot/fastboot'])
      cipd_packages.append(
          ('fastboot', 'fuchsia/infra/external/fastboot/linux-amd64', 'latest'),
      )
    if not pave:
      botanist_cmd.append('-netboot')
    if host_cmd:
      botanist_cmd.extend(['-hacky-host-cmd'] + host_cmd)

    # Add the kernel command line arg for invoking runcmds.
    botanist_cmd.append(
        'zircon.autorun.system=/boot/bin/sh+/boot/%s' % RUNCMDS_BOOTFS_PATH)

    isolated_hash = self._isolate_images(build, image_manifest_name)

    dimensions = {
        'pool': test_pool,
        'device_type': device_type,
    }
    dimensions.update(extra_dimensions)

    return self.m.swarming.task_request(
        name=task_name,
        cmd=botanist_cmd,
        isolated=isolated_hash,
        dimensions=dimensions,
        io_timeout_secs=TEST_IO_TIMEOUT_SECS,
        hard_timeout_secs=timeout_secs,
        outputs=[output_archive_name],
        cipd_packages=cipd_packages,
    )

  def _extract_test_results(self, device_type, archive_path, shard_name='', leak_to=None):
    """Extracts test results from an archive.

    The format of the archive depends on device_type, so that is used to
    determine the method we use to extract test results.

    Args:
      device_type (str): The type of device tests were run on.
      archive_path (Path): The path to the archive which contains test results.
      leak_to (Path): Optionally leak the contents of the archive to a
        directory.
      shard_name (str): The optional name of the shard for which we're
        extracting test results. This will be included in the step name for
        testing purposes.

    Returns:
      A dict mapping a filepath relative to the root of the archive to the
      contents of that file in the archive.
    """
    step_name = 'extract results'
    if shard_name:
      step_name = 'extract %s results' % shard_name
    if device_type == 'QEMU':
      return self.m.minfs.copy_image(
          step_name=step_name,
          image_path=archive_path,
          out_dir=leak_to,
      ).raw_io.output_dir
    else:
      self.m.tar.ensure_tar()
      return self.m.tar.extract(
          step_name=step_name,
          path=archive_path,
          directory=self.m.raw_io.output_dir(leak_to=leak_to),
      ).raw_io.output_dir

  def _decrypt_secrets(self, build):
    """Decrypts the secrets included in the build.

    Args:
      build (FuchsiaBuildResults): The build for which secret specs were
        generated.

    Returns:
      The dictionary that maps secret spec name to the corresponding plaintext.
    """
    self.m.cloudkms.ensure_cloudkms()

    secret_spec_dir = build.fuchsia_build_dir.join('secret_specs')
    secrets_map = {}
    with self.m.step.nest('process secret specs'):
      secret_spec_files = self.m.file.listdir('list', secret_spec_dir)
      for secret_spec_file in secret_spec_files:
        basename = self.m.path.basename(secret_spec_file)
        # Skip the 'ciphertext' subdirectory.
        if basename == 'ciphertext':
          continue

        secret_name, _ = basename.split('.json', 1)
        secret_spec = self.m.json.read('read spec for %s' % secret_name,
                                       secret_spec_file).json.output

        # For each test spec file <name>.json in this directory, there is an
        # associated ciphertext file at ciphertext/<name>.ciphertext.
        ciphertext_file = secret_spec_dir.join('ciphertext',
                                               '%s.ciphertext' % secret_name)

        key_path = secret_spec['cloudkms_key_path']
        secrets_map[secret_name] = self.m.cloudkms.decrypt(
            'decrypt secret for %s' % secret_name, key_path, ciphertext_file,
            self.m.raw_io.output()).raw_io.output
    return secrets_map

  def test(self,
           build,
           test_pool,
           test_cmds,
           device_type,
           timeout_secs=40 * 60,
           pave=True,
           external_network=False,
           requires_secrets=False,
           extra_dimensions={},
           host_cmd=[]):
    """Tests a Fuchsia build on the specified device.

    Expects the build and artifacts to be at the same place they were at
    the end of the build.

    Args:
      build (FuchsiaBuildResults): The Fuchsia build to test.
      test_pool (str): Swarming pool from which the test task will be drawn.
      timeout_secs (int): The amount of seconds to wait for the tests to
        execute before giving up.
      external_network (bool): Whether to enable access to the external
        network when executing tests. Ignored if device_type != 'QEMU'.
      requires_secrets (bool): Whether tests require plaintext secrets;
        ignored if device_type == 'QEMU'.
      pave (bool): Whether to pave the image to disk. Ignored if
        device_type == 'QEMU'.
      extra_dimensions (dict): Additional dimensions for swarming allocation
      host_cmd (List(string)): Command to run on host after paving

    Returns:
      A FuchsiaTestResults representing the completed test.
    """
    # TODO(IN-831): Remove "extra_dimensions" and "host_cmd" once ACTS is migrated to
    #               use standard host-target-interation test infra

    assert bool(test_cmds)
    assert bool(device_type)

    runcmds_path = self.m.path['cleanup'].join('runcmds')
    self._create_runcmds_script(device_type, test_cmds, runcmds_path)

    # Inject the runcmds script into the bootfs image.
    if not pave and device_type != 'QEMU':
      zbi_name = 'netboot'
    else:
      zbi_name = 'zircon-a'
    new_zbi_filename = 'test-infra.zbi'
    new_zbi_path = build.fuchsia_build_dir.join(new_zbi_filename)
    self.m.zbi.copy_and_extend(
        step_name='create test zbi',
        input_image=build.fuchsia_build_dir.join(build.images[zbi_name]['path']),
        output_image=new_zbi_path,
        manifest={RUNCMDS_BOOTFS_PATH: runcmds_path},
    )
    build.images[zbi_name]['path'] = new_zbi_filename

    if device_type == 'QEMU':
      secret_bytes = ''
      if requires_secrets:
        secret_bytes = self.m.json.dumps(self._decrypt_secrets(build))
      task = self._construct_qemu_task_request(
          task_name='all tests',
          build=build,
          test_pool=test_pool,
          timeout_secs=timeout_secs,
          external_network=external_network,
          secret_bytes=secret_bytes,
      )
    else:
      task = self._construct_device_task_request(
          task_name='all tests',
          device_type=device_type,
          build=build,
          test_pool=test_pool,
          pave=pave,
          timeout_secs=timeout_secs,
          extra_dimensions=extra_dimensions,
          host_cmd=host_cmd,
      )

    with self.m.context(infra_steps=True):
      # Spawn task.
      tasks_json = self.m.swarming.spawn_tasks(tasks=[task])

      # Collect results.
      results = self.m.swarming.collect(
          tasks_json=self.m.json.input(tasks_json))
      assert len(results) == 1, 'len(%s) != 1' % repr(results)
      result = results[0]

    symbolizer_output = self.m.path['cleanup'].join('symbolizer-output.json')
    self.analyze_collect_result(
        'task results',
        result=result,
        build_dir=build.fuchsia_build_dir,
        symbolizer_output=symbolizer_output,
        checkout_root=build.checkout_root,
    )

    with self.m.context(infra_steps=True):
      # result.outputs contains the file outputs produced by the Swarming task,
      # returned via isolate. It's a mapping of the 'name' of the output,
      # represented as its relative path within the isolated it was returned in,
      # to a Path object pointing to its location on the local disk. For each of
      # the above tasks, there should be exactly one output.
      assert len(result.outputs) == 1, 'len(%s) != 1' % repr(result.outputs)
      archive_name = result.outputs.keys()[0]

      test_results_dir = self.results_dir_on_host.join('target', result.id)
      test_results_map = self._extract_test_results(
          device_type=device_type,
          archive_path=result.outputs[archive_name],
          # Write test results to a subdirectory of |results_dir_on_host|
          # so as not to collide with host test results.
          leak_to=test_results_dir,
      )

    return FuchsiaTestResults(
        name='all',
        build_dir=build.fuchsia_build_dir,
        results_dir=test_results_dir,
        zircon_kernel_log=result.output,
        outputs=test_results_map,
        api=self.m,
        checkout_root=build.checkout_root,
        symbolizer_output=symbolizer_output,

    )

  # TODO(mknyszek): Rename to test and delete test when this is stable.
  def test_in_shards(self, test_pool, build, environment_label='', 
                     timeout_secs=40 * 60):
    """Tests a Fuchsia build by sharding.

    Expects the build and artifacts to be at the same place they were at
    the end of the build.

    Args:
      test_pool (str): The Swarming pool to schedule test tasks in.
      build (FuchsiaBuildResults): The Fuchsia build to test.
      environment_label (str): test environment label on which the testsharder
        will key.
      timeout_secs (int): The amount of seconds to wait for the tests to
        execute before giving up.

    Returns:
      A list of FuchsiaTestResults representing the completed test tasks that
      were not subject to an infra failure.
    """
    # Run the testsharder to collect test specifications and shard them.
    shards = self.m.testsharder.execute(
        'create test shards',
        fuchsia_build_dir=build.fuchsia_build_dir,
        label=environment_label,
    )

    self.m.swarming.ensure_swarming(version='latest')

    # Generate Swarming task requests.
    task_requests = []
    shard_name_to_device_type = {}
    for shard in shards:
      with self.m.step.nest('shard %s' % shard.name):
        shard_name_to_device_type[shard.name] = shard.device_type

        # Produce runtests file for shard.
        test_locations = []
        for test in shard.tests:
          test_locations.append(test.location)
        runtests_file = self.m.path['cleanup'].join('tests-%s' % shard.name)
        self.m.file.write_text(
            name='write test list',
            dest=runtests_file,
            text_data='\n'.join(test_locations) + '\n',
        )
        self.m.step.active_result.presentation.logs['tests-%s' % shard.name] = test_locations

        # Produce runcmds script for shard.
        runtests_file_bootfs_path = 'infra/shard.run'
        runcmds_path = self.m.path['cleanup'].join('runcmds-%s' % shard.name)
        self._create_runcmds_script(
            device_type=shard.device_type,
            test_cmds=[
                'runtests -o %s -f /boot/%s' % (
                    self.results_dir_on_target,
                    runtests_file_bootfs_path,
                )
            ],
            output_path=runcmds_path,
        )

        # Create new zbi image for shard and update the associated image path.
        shard_zbi_filename = 'fuchsia-%s.zbi' % shard.name
        shard_zbi_path = build.fuchsia_build_dir.join(shard_zbi_filename)
        self.m.zbi.copy_and_extend(
          step_name='create zbi',
          # TODO(IN-655): Add support for using the netboot image in non-paving
          # cases.
          input_image=build.fuchsia_build_dir.join(build.images['zircon-a']['path']),
          output_image=shard_zbi_path,
          manifest={
              RUNCMDS_BOOTFS_PATH: runcmds_path,
              runtests_file_bootfs_path: runtests_file,
          },
        )
        build.images['zircon-a']['path'] = shard_zbi_filename

        if shard.device_type == 'QEMU':
          task_requests.append(self._construct_qemu_task_request(
              task_name=shard.name,
              test_pool=test_pool,
              build=build,
              timeout_secs=timeout_secs,
              # TODO(IN-654): Add support for external_network and secret_bytes.
              external_network=False,
              secret_bytes='',
          ))
        else:
          task_requests.append(self._construct_device_task_request(
              task_name=shard.name,
              test_pool=test_pool,
              device_type=shard.device_type,
              build=build,
              timeout_secs=timeout_secs,
              # TODO(IN-655): Add support for non-paving tests.
              pave=True,
          ))

    with self.m.context(infra_steps=True):
      # Spawn tasks.
      tasks_json = self.m.swarming.spawn_tasks(tasks=task_requests)

      # Collect results.
      results = self.m.swarming.collect(
          tasks_json=self.m.json.input(tasks_json))

    # Iterate over all task results, check them, and collect test results.
    fuchsia_test_results = []
    symbolizer_output = self.m.path['cleanup'].join('symbolizer-output.json')
    with self.m.step.defer_results():
      for result in results:
        with self.m.context(infra_steps=True):
          # Figure out what happened to the swarming tasks.
          self.analyze_collect_result(
              step_name='%s task results' % result.name,
              result=result,
              build_dir=build.fuchsia_build_dir,
              symbolizer_output=symbolizer_output,
              checkout_root=build.checkout_root,
          )
          # Extract results if the task was not subject to an infra failure;
          # otherwise, a step failure will raised on exiting the defer_results()
          # scope.
          if result.state == self.m.swarming.TaskState.SUCCESS:
            # There should only be one archive.
            assert len(result.outputs) == 1, 'len(%s) != 1' % repr(result.outputs)
            archive_name = result.outputs.keys()[0]
            results_dir = self.results_dir_on_host.join(result.id)
            test_results_map = self._extract_test_results(
                shard_name=result.name,
                device_type=shard_name_to_device_type[result.name],
                archive_path=result.outputs[archive_name],
                # Write test results to the a subdirectory of |results_dir_on_host|
                # so as not to collide with host test results.
                leak_to=results_dir,
            )

            # Analyze results if extraction was successful; otherwise, a step
            # failure will raised on exiting the defer_results() scope.
            if test_results_map.is_ok:
              with self.m.context(infra_steps=False):
                test_results = FuchsiaTestResults(
                    name=result.name,
                    build_dir=build.fuchsia_build_dir,
                    results_dir=results_dir,
                    zircon_kernel_log=result.output,
                    outputs=test_results_map.get_result(),
                    api=self.m,
                    checkout_root=build.checkout_root,
                    symbolizer_output=symbolizer_output,
                )
                fuchsia_test_results.append(test_results)

    return fuchsia_test_results

  def analyze_collect_result(self, step_name, result, build_dir,
                             checkout_root, symbolizer_output=None):
    """Analyzes a swarming.CollectResult and reports results as a step.

    Args:
      step_name (str): The display name of the step for this analysis.
      result (swarming.CollectResult): The swarming collection result to analyze.
      build_dir (Path): A path to the build directory for symbolization artifacts.
      symbolizer_output (Path|None): A path to a file to write symbolized output.

    Raises:
      A StepFailure if a kernel panic is detected, or if the tests timed out.
      An InfraFailure if the swarming task failed for a different reason.
    """
    if result.state == self.m.swarming.TaskState.RPC_FAILURE:
      raise self.m.step.InfraFailure('Failed to collect: %s' % result.output)
    elif result.state == self.m.swarming.TaskState.NO_RESOURCE:
      raise self.m.step.InfraFailure('Found no bots to run this task')
    elif result.state == self.m.swarming.TaskState.EXPIRED:
      raise self.m.step.InfraFailure('Timed out waiting for a bot to run on')
    elif result.state == self.m.swarming.TaskState.BOT_DIED:
      raise self.m.step.InfraFailure('The bot running this task died')
    elif result.state == self.m.swarming.TaskState.CANCELED:
      raise self.m.step.InfraFailure('The task was canceled before it could run')
    elif result.state == self.m.swarming.TaskState.KILLED:
      raise self.m.step.InfraFailure('The task was killed mid-execution')

    with self.m.step.nest(step_name) as step_result:
      if result.output:
        if symbolizer_output:
          # Always symbolize the result output if present in this case.
          self._symbolize(build_dir, result.output, checkout_root, symbolizer_output)
      kernel_output_lines = result.output.split('\n')
      step_result.presentation.logs['kernel log'] = kernel_output_lines

      # A kernel panic may be present in the logs even if the task timed out, so
      # check for that first.
      if 'KERNEL PANIC' in result.output:
        step_result.presentation.step_text = 'kernel panic'
        step_result.presentation.status = self.m.step.FAILURE
        raise self.m.step.StepFailure(
            'Found kernel panic. See symbolized output for details.')

      elif result.state == self.m.swarming.TaskState.TIMED_OUT:
        # If we have a timeout with a successful collect, then this must be an
        # io_timeout failure, since task timeout > collect timeout.
        step_result.presentation.step_text = 'i/o timeout'
        step_result.presentation.status = self.m.step.FAILURE
        failure_lines = [
            'I/O timed out. Last 10 lines of kernel output:',
        ] + kernel_output_lines[-10:]
        raise self.m.step.StepTimeout('\n'.join(failure_lines),
                                      '%s seconds' % TEST_IO_TIMEOUT_SECS)

      elif result.state == self.m.swarming.TaskState.TASK_FAILURE:
         step_result.presentation.status = self.m.step.EXCEPTION
         raise self.m.step.InfraFailure(
             'Swarming task failed:\n%s' % result.output)

  def _analyze_test_results(self, test_results):
    """Analyzes test results represented by FuchsiaTestResults objects
    Logs individual test results in separate steps.

    Args:
      test_results (FuchsiaTestResults): Fuchsia test result object
    """
    assert test_results.summary
    with self.m.step.nest('%s test results' % test_results.name):
      # Log the summary file's contents.
      raw_summary_log = test_results.raw_summary.split('\n')
      self.m.step.active_result.presentation.logs[
          'summary.json'] = raw_summary_log

      # Log the contents of each output file mentioned in the summary.
      # Note this assumes the outputs are all valid unicode (See IN-656).
      for output_name, output_path in test_results.summary.get('outputs',
                                                               {}).iteritems():
        output_str = test_results.outputs[output_path]
        self.m.step.active_result.presentation.logs[output_name] = (
            output_str.split('\n'))

      root_dir = str(test_results.checkout_root)

      def report_test_result(test, output, passed):
        # For host paths, replace the Fuchsia root with '//', the standard
        # shorthand used in GN and documentation.
        if test.startswith(root_dir):
          test = '//%s' % os.path.relpath(test, root_dir)
        step_result = self.m.step(test, None)
        step_result.presentation.logs['stdio'] = output.split('\n')
        if not passed:
          step_result.presentation.status = self.m.step.FAILURE

      for test, output in test_results.failed_test_outputs.iteritems():
        report_test_result(test, output, passed=False)
      with self.m.step.nest('all passed tests'):
        for test, output in test_results.passed_test_outputs.iteritems():
          report_test_result(test, output, passed=True)

  def _tar_fuchsia_packages(self, build_results):
    """Collects Fuchsia packages generated by the build into a tarball.

    Args:
      build_results (FuchsiaBuildResults): The Fuchsia build results to get
        artifacts from.
    """
    # Begin creating Fuchsia packages archive.
    self.m.tar.ensure_tar()
    archive = self.m.tar.create(
        build_results.archives['package-archive'], compression='gzip')

    # self.m.path['cleanup'].join('packages.tar.gz')

    # Add targets and blobs under 'targets' and 'blobs'. These directories
    # together make up complete Fuchsia packages which may be pushed into the
    # system.
    amber_repo_dir = build_results.fuchsia_build_dir.join(
        'amber-files', 'repository')
    archive.add(amber_repo_dir.join('targets'), directory=amber_repo_dir)
    archive.add(amber_repo_dir.join('blobs'), directory=amber_repo_dir)

    host_build_dir = build_results.fuchsia_build_dir.join('host_x64')
    archive.add(
        host_build_dir.join('pm'), directory=build_results.fuchsia_build_dir)

    # Add the keys used to sign the OTA metadata.
    # TODO(jmatt): This is a near-term solution for shuffling keys around, we'll
    #   do something better in the future.
    amber_src_dir = build_results.checkout_root.join('garnet', 'go', 'src', 'amber')
    archive.add(amber_src_dir.join('keys'), amber_src_dir)

    # Tar the files.
    archive.tar('tar fuchsia packages')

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
      # TODO(INTK-881): Soon the build will actually present this archive and
      # we will no longer need to do the tarring ourselves here.
      if name == 'package-archive':
        self._tar_fuchsia_packages(build_results)
      self.m.gsutil.upload_file_to_gcs(path, gcs_bucket)

    # Upload build metrics.
    self._upload_tracing_data(build_results, gcs_bucket)
    self._run_bloaty(build_results, gcs_bucket)
    self._upload_fvm_size(build_results)

  def _upload_package_snapshot(self, build_results, repo):
    # Upload a new table row describing this particular build. Other tables' rows
    # are linked into this table using the build id as a foreign key.
    builds_entry = {
      'bucket':self.m.buildbucket.bucket_v1,
      'builder':self.m.buildbucket.builder_name,
      'build_id':self.m.buildbucket.build.id,
      'gitiles_commit': [self.m.buildbucket.gitiles_commit.id],
      'datetime':str(self.m.buildbucket.build.create_time.ToDatetime()),
      'start_time':str(self.m.buildbucket.build.start_time.ToDatetime()),
      'repo':repo,
      'arch':build_results.target,
      'product':build_results.product,
      'board':build_results.board,
      'channel':[''],
    }

    self.m.bqupload.insert(
        step_name='add table row: %s/%s/builds_beta' % (BIGQUERY_PROJECT,
                                                        BIGQUERY_ARTIFACTS_DATASET),
        project=BIGQUERY_PROJECT,
        dataset=BIGQUERY_ARTIFACTS_DATASET,
        table='builds_beta',
        data_file=self.m.json.input(builds_entry),
    )

    # Upload a new table row for the system snapshot data generated during this build
    snapshot_path = build_results.fuchsia_build_dir.join('obj', 'build',
                                                         'images', 'system.snapshot')
    snapshot = self.m.file.read_raw('read package snapshot file', snapshot_path)
    build_packages_entry = {
      'build_id':self.m.buildbucket.build.id,
      'snapshot':snapshot,
    }
    self.m.bqupload.insert(
        step_name='add table row: %s/%s/build_packages_beta' % (BIGQUERY_PROJECT,
                                                                BIGQUERY_ARTIFACTS_DATASET),
        project=BIGQUERY_PROJECT,
        dataset=BIGQUERY_ARTIFACTS_DATASET,
        table='build_packages_beta',
        data_file=self.m.json.input(build_packages_entry),
    )

  def _process_coverage(self, test_results, gcs_bucket, symbolizer_output):
    self.m.gsutil.ensure_gsutil()

    with self.m.context(infra_steps=True):
      cipd_dir = self.m.path['cleanup'].join('cipd')
      pkgs = self.m.cipd.EnsureFile()
      pkgs.add_package('fuchsia/tools/covargs/${platform}', 'latest')
      self.m.cipd.ensure(cipd_dir, pkgs)

    host_platform = HOST_PLATFORMS[self.m.platform.arch][self.m.platform.bits]
    downloads_dir = test_results.checkout_root.join('zircon', 'prebuilt',
                                                  'downloads')
    clang_dir = downloads_dir.join('clang', 'bin')

    output_dir = self.m.path['cleanup'].join('coverage')
    self.m.step(
        'covargs',
        [
            cipd_dir.join('covargs'),
            '-summary',
            test_results.results_dir.join('summary.json'),
            # TODO: this is already in build_results, maybe we should pass it
            # to this method rather than constructing it manually.
            '-ids',
            test_results.build_dir.join('ids.txt'),
            '-symbolize-dump',
            symbolizer_output,
            '-output-dir',
            output_dir,
            '-llvm-profdata',
            clang_dir.join('llvm-profdata'),
            '-llvm-cov',
            clang_dir.join('llvm-cov'),
        ])

    # TODO: move this into gsutil module/deduplicate this with other GCS logic
    dst = 'builds/%s/coverage' % self.m.buildbucket.build_id
    step_result = self.m.gsutil(
        'cp',
        '-r',
        '-z',
        'html',
        '-a',
        'public-read',
        output_dir,
        'gs://%s/%s' % (gcs_bucket, dst),
        name='upload coverage',
        multithreaded=True)
    step_result.presentation.links['index.html'] = self.m.gsutil._http_url(
        gcs_bucket, self.m.gsutil.join(dst, 'index.html'),
        True)

  def _upload_tracing_data(self, build_results, gcs_bucket):
    """Uploads GN and ninja tracing results for this build to GCS"""
    # Only upload if the bucket is specified.
    gn_data = self._extract_gn_tracing_data(build_results)
    ninja_data = self._extract_ninja_tracing_data(build_results)
    self.m.gsutil.upload_file_to_gcs(gn_data, gcs_bucket, hash=False)
    self.m.gsutil.upload_file_to_gcs(ninja_data, gcs_bucket, hash=False)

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
    image_name = 'storage-sparse'
    if image_name not in build_results.images:
      return
    fvm_tool_path = build_results.zircon_build_dir.join('tools', 'fvm')
    image_path = build_results.fuchsia_build_dir.join(
        build_results.images[image_name]['path'])
    fvm_size_result = self.m.step('fvm size',
        [fvm_tool_path, image_path, 'size'],
        stdout=self.m.raw_io.output(),
        step_test_data=lambda: self.m.raw_io.test_api.stream_output('123'))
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
      'image_name': image_name,
      'image_size': int(fvm_size_result.stdout),
    }
    fvm_size_path = self.m.path['cleanup'].join('fvm_size.json')
    self.m.file.write_raw('write fvm size',
                          fvm_size_path,
                          self.m.json.dumps(fvm_size_data))
    self.m.bqupload.insert(
        'upload fvm size', 'fuchsia-infra', 'fuchsia_build', 'fvm_size',
        fvm_size_path)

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
