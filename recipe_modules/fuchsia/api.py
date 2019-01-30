# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
from recipe_engine import recipe_api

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

# The PCI address to use for the block device to contain test results.
TEST_FS_PCI_ADDR = '06.0'

# How long to wait (in seconds) before killing the test swarming task if there's
# no output being produced.
TEST_IO_TIMEOUT_SECS = 180

# The path in the BootFS manifest that we want runcmds to show up at.
RUNCMDS_BOOTFS_PATH = 'infra/runcmds'

# Please use led to test zircon and fuchsia recipe runs when updating these pins.
BOTANIST_CIPD_VERSION = 'git_revision:03587ff54cc1bcf03f9b2bcd9c7ad8fbaa4c39cf'
TESTRUNNER_CIPD_VERSION = 'git_revision:ff5cf19bcd7e49a64d236e1e1eeca8555af170a3'

# Name of BigQuery project and table for uploading artifacts.
BIGQUERY_PROJECT = 'fuchsia-infra'
BIGQUERY_ARTIFACTS_DATASET = 'artifacts'

# Image manifest names produced by the build.
IMAGES_JSON = 'images.json'

TEST_RESULTS_ARCHIVE_NAME = 'out.tar'
TEST_RESULTS_MINFS_NAME = 'output.fs'

class FuchsiaApi(recipe_api.RecipeApi):
  """APIs for checking out, building, and testing Fuchsia."""

  def __init__(self, swarming_expiration_timeout_secs, *args, **kwargs):
    super(FuchsiaApi, self).__init__(*args, **kwargs)
    self._swarming_expiration_timeout_secs = swarming_expiration_timeout_secs

  def _symbolize(self, build_dir, data, checkout_root, json_output=None):
    """Invokes zircon's symbolization script to symbolize the given data."""
    downloads_dir = checkout_root.join('zircon', 'prebuilt', 'downloads')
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

  def _isolate_build_artifacts(self, isolate_tree, build, shard=None):
    """Populates a tree with build artifacts and isolates it.

    Specifically, the following is linked into or created within the tree:
      - The images in the build are linked in and manifest of them is created
        in the root, if targeting a fuchsia device;
      - The Linux/Mac tests in the shard and their runtime dependencies.

    Args:
      isolate_tree (api.file.SymlinkTree): A tree into which artifacts may be
        linked.
      build (FuchsiaBuildResults): The result of a fuchsia build.
      shard (api.testsharder.Shard|None): A test shard.

    Returns:
      The isolated hash that may be used to reference and download the
      artifacts.
    """
    def register_link(relpath):
      """Prepares a symlink of a relative path within the build directory to the tree."""
      isolate_tree.register_link(
          target=build.fuchsia_build_dir.join(relpath),
          linkname=isolate_tree.root.join(relpath),
      )

    # TODO(IN-931): Remove `shard is None` condition once device and QEMU
    # codepaths are passing shard and using _construct_test_task_request().
    if shard is None or shard.targets_fuchsia:
      image_list = build.images.values()
      image_manifest_path = isolate_tree.root.join(IMAGES_JSON)
      self._write_json('write image manifest', image_list, image_manifest_path)
      for image in image_list:
        register_link(image['path'])

    if shard:
      for test in shard.tests:
        if test.os in ['linux', 'mac']:
          register_link(test.location)
          for dep in test.deps:
            # GN might record a test as its own runtime dependency.
            if dep != test.location:
              register_link(dep)

    isolate_tree.create_links('create tree of build artifacts')
    isolated = self.m.isolated.isolated(isolate_tree.root)
    isolated.add_dir(isolate_tree.root)
    return isolated.archive('isolate build artifacts')

  @property
  def botanist_version(self):
    """The current version of botanist being used."""
    return BOTANIST_CIPD_VERSION

  @property
  def testrunner_version(self):
    """The current version of testrunner being used."""
    return TESTRUNNER_CIPD_VERSION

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
    return self.m.testing.FuchsiaTestResults(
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

    # To freely archive files from the build directory, the source, and those we
    # dynamically create, we create a tree of symlinks in a fresh directory and
    # isolate that. This solves the problems of (a) finding a root directory
    # that works for all artifacts, (b) being able to create files in that
    # directory without fear of collision, and (c) not having to isolate
    # extraneous files.
    isolate_tree = self.m.file.symlink_tree(root=self.m.path.mkdtemp('isolate'))

    # As part of running tests, we'll send a MinFS image over to another machine
    # which will be declared as a block device in QEMU, at which point
    # Fuchsia will mount it and write test output to. We choose 1G for the
    # MinFS image arbitrarily, as it appears it can hold our test output
    # comfortably without going overboard on size.
    #
    minfs_image_path = isolate_tree.root.join(TEST_RESULTS_MINFS_NAME)
    self.m.minfs.create(minfs_image_path, '1G', name='create test image')

    botanist_cmd = [
      './botanist/botanist',
      'qemu',
      '-qemu-dir', './qemu/bin',
      '-images', IMAGES_JSON,
      '-arch', build.target,
      '-minfs', TEST_RESULTS_MINFS_NAME,
      '-pci-addr', TEST_FS_PCI_ADDR,
      '-use-kvm'
    ] # yapf: disable

    if external_network:
      botanist_cmd.append('-enable-networking')

    botanist_cmd.append(
        'zircon.autorun.system=/boot/bin/sh+/boot/%s' % RUNCMDS_BOOTFS_PATH)

    isolated_hash = self._isolate_build_artifacts(isolate_tree, build)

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
        outputs=[TEST_RESULTS_MINFS_NAME],
        cipd_packages=[
            ('qemu', 'fuchsia/qemu/linux-%s' % cipd_arch, 'latest'),
            ('botanist', 'fuchsia/tools/botanist/linux-%s' % cipd_arch,
             self.botanist_version),
        ],
    )

  def _construct_device_task_request(self,
                                     task_name,
                                     device_type,
                                     build,
                                     test_pool,
                                     pave,
                                     timeout_secs,
                                     extra_dimensions={},
                                     host_cmd=[]):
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
    botanist_cmd = [
      './botanist/botanist',
      'zedboot',
      '-properties', '/etc/botanist/config.json',
      '-images', IMAGES_JSON,
      '-results-dir', self.results_dir_on_target,
      '-out', TEST_RESULTS_ARCHIVE_NAME,
    ] # yapf: disable

    cipd_packages = [
        ('botanist', 'fuchsia/tools/botanist/linux-amd64',
         self.botanist_version),
    ]
    if build.target == 'arm64':
      botanist_cmd.extend(['-fastboot', './fastboot/fastboot'])
      cipd_packages.append(
          ('fastboot', 'fuchsia/infra/external/fastboot/linux-amd64',
           'latest'),)
    if not pave:
      botanist_cmd.append('-netboot')
    if host_cmd:
      botanist_cmd.extend(['-hacky-host-cmd'] + host_cmd)

    # Add the kernel command line arg for invoking runcmds.
    botanist_cmd.append(
        'zircon.autorun.system=/boot/bin/sh+/boot/%s' % RUNCMDS_BOOTFS_PATH)

    # To freely archive files from the build directory, the source, and those we
    # dynamically create, we create a tree of symlinks in a fresh directory and
    # isolate that. This solves the problems of (a) finding a root directory
    # that works for all artifacts, (b) being able to create files in that
    # directory without fear of collision, and (c) not having to isolate
    # extraneous files.
    isolate_tree = self.m.file.symlink_tree(root=self.m.path.mkdtemp('isolate'))
    isolated_hash = self._isolate_build_artifacts(isolate_tree, build)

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
        expiration_secs=self._swarming_expiration_timeout_secs,
        io_timeout_secs=TEST_IO_TIMEOUT_SECS,
        hard_timeout_secs=timeout_secs,
        outputs=[TEST_RESULTS_ARCHIVE_NAME],
        cipd_packages=cipd_packages,
    )

  def _construct_test_task_request(self, build, shard, timeout_secs):
    """Constructs a Swarming task request to run Fuchsia tests.

    Args:
      build (FuchsiaBuildResults): The Fuchsia build to test.
      shard (api.testsharder.Shard): A shard of tests.
      timeout_secs (int): The amount of seconds to wait for the tests to
        execute before giving up.

    Returns:
      An api.swarming.TaskRequest representing the swarming task request.
    """
    # TODO(IN-931): Only valid for Linux/Mac tests. Extend to device tests as
    # well.
    assert not shard.targets_fuchsia

    # To freely archive files from the build directory, the source, and those we
    # dynamically create, we create a tree of symlinks in a fresh directory and
    # isolate that. This solves the problems of (a) finding a root directory
    # that works for all artifacts, (b) being able to create files in that
    # directory without fear of collision, and (c) not having to isolate
    # extraneous files.
    isolate_tree = self.m.file.symlink_tree(root=self.m.path.mkdtemp('isolate'))

    test_manifest = 'tests.json'
    self._write_json('write test manifest',
                     [test.render_to_jsonish() for test in shard.tests],
                     isolate_tree.root.join(test_manifest))

    testrunner_cmd = [
      './testrunner/testrunner',
      '-archive', TEST_RESULTS_ARCHIVE_NAME,
      test_manifest,
    ]
    outputs = [ TEST_RESULTS_ARCHIVE_NAME ]

    isolated_hash = self._isolate_build_artifacts(isolate_tree, build, shard)
    dimensions = {'pool': 'fuchsia.tests'}
    dimensions.update(shard.dimensions)

    cipd_packages=[
        ('testrunner', 'fuchsia/tools/testrunner/linux-amd64', self.testrunner_version),
    ]

    return self.m.swarming.task_request(
        name=shard.name,
        cmd=testrunner_cmd,
        isolated=isolated_hash,
        dimensions=dimensions,
        expiration_secs=self._swarming_expiration_timeout_secs,
        io_timeout_secs=TEST_IO_TIMEOUT_SECS,
        hard_timeout_secs=timeout_secs,
        outputs=outputs,
        cipd_packages=cipd_packages,
    )

  def _extract_test_results(self,
                            step_name,
                            is_qemu,
                            archive_path,
                            leak_to=None):
    """Extracts test results from an archive.

    The format of the archive depends on device_type, so that is used to
    determine the method we use to extract test results.

    Args:
      step_name (str): The name of the step.
      is_qemu (bool): Whether it is QEMU test results that are to be extracted,
        in which case it is assumed that the archive in question is a minfs
        image; else, it is assumed that it is a tar file.
      archive_path (Path): The path to the archive which contains test results.
      leak_to (Path): Optionally leak the contents of the archive to a
        directory.

    Returns:
      A dict mapping a filepath relative to the root of the archive to the
      contents of that file in the archive.
    """
    if is_qemu:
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
        input_image=build.fuchsia_build_dir.join(
            build.images[zbi_name]['path']),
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
          step_name='extract results',
          is_qemu=device_type == 'QEMU',
          archive_path=result.outputs[archive_name],
          # Write test results to a subdirectory of |results_dir_on_host|
          # so as not to collide with host test results.
          leak_to=test_results_dir,
      )

    return self.m.testing.FuchsiaTestResults(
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
  def test_in_shards(self,
                     test_pool,
                     build,
                     environment_label='',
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
        build_dir=build.fuchsia_build_dir,
        label=environment_label,
    )

    self.m.swarming.ensure_swarming(version='latest')

    # Generate Swarming task requests.
    task_requests = []
    is_qemu = {}
    for shard in shards:
      with self.m.step.nest('shard %s' % shard.name):
        is_qemu[shard.name] = shard.device_type == 'QEMU'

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
        self.m.step.active_result.presentation.logs['tests-%s' %
                                                    shard.name] = test_locations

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
            input_image=build.fuchsia_build_dir.join(
                build.images['zircon-a']['path']),
            output_image=shard_zbi_path,
            manifest={
                RUNCMDS_BOOTFS_PATH: runcmds_path,
                runtests_file_bootfs_path: runtests_file,
            },
        )
        build.images['zircon-a']['path'] = shard_zbi_filename

        # TODO(IN-931): Move device tests over to using
        # _construct_test_task_request as well.
        if not shard.targets_fuchsia:
          task_requests.append(self._construct_test_task_request(
              build=build,
              shard=shard,
              timeout_secs=timeout_secs,
          ))
        elif shard.device_type == 'QEMU':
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
          task_requests.append(
              self._construct_device_task_request(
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
            assert len(result.outputs) == 1, 'len(%s) != 1' % repr(result.outputs)
            archive_name = result.outputs.keys()[0]
            results_dir = self.results_dir_on_host.join(result.id)
            test_results_map = self._extract_test_results(
              step_name='extract %s results' % result.name,
              is_qemu=is_qemu[result.name],
              archive_path=result.outputs[archive_name],
              # Write test results to the a subdirectory of |results_dir_on_host|
              # so as not to collide with host test results.
              leak_to=results_dir,
            )

            # Analyze results if extraction was successful; otherwise, a step
            # failure will raised on exiting the defer_results() scope.
            if test_results_map.is_ok:
              with self.m.context(infra_steps=False):
                test_results = self.m.testing.FuchsiaTestResults(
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

  def analyze_collect_result(self,
                             step_name,
                             result,
                             build_dir,
                             checkout_root,
                             symbolizer_output=None):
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
      raise self.m.step.InfraFailure(
          'The task was canceled before it could run')
    elif result.state == self.m.swarming.TaskState.KILLED:
      raise self.m.step.InfraFailure('The task was killed mid-execution')

    with self.m.step.nest(step_name) as step_result:
      if result.output:
        if symbolizer_output:
          # Always symbolize the result output if present in this case.
          self._symbolize(build_dir, result.output, checkout_root,
                          symbolizer_output)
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

  # This method cannot live in api.json, as it makes use of api.file, which
  # already depends on api.json.
  def _write_json(self, step_name, obj, path):
    """Write a python object to JSON.

    Args:
      step_name (str): The name of the step.
      obj (Python object): Python object to be written as JSON.
      path (Path): The path at which to write the file.
    """
    obj_raw = self.m.json.dumps(obj, indent=2)
    self.m.file.write_raw(step_name, path, obj_raw)
    self.m.step.active_result.presentation.logs[self.m.path.basename(path)] = (
        obj_raw.splitlines()
    )
