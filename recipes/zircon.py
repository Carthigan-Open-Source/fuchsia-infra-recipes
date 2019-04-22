# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for building Zircon."""

import contextlib
import pipes
import re

from recipe_engine.config import Enum, List
from recipe_engine.recipe_api import Property, StepFailure


DEPS = [
  'infra/artifacts',
  'infra/checkout',
  'infra/experimental',
  'infra/fuchsia',
  'infra/goma',
  'infra/gn',
  'infra/jiri',
  'infra/minfs',
  'infra/ninja',
  'infra/tar',
  'infra/testing',
  'infra/zbi',
  'recipe_engine/buildbucket',
  'recipe_engine/cipd',
  'recipe_engine/context',
  'recipe_engine/file',
  'recipe_engine/isolated',
  'recipe_engine/json',
  'recipe_engine/path',
  'recipe_engine/platform',
  'recipe_engine/properties',
  'recipe_engine/python',
  'recipe_engine/raw_io',
  'recipe_engine/source_manifest',
  'recipe_engine/step',
  'recipe_engine/swarming',
  'recipe_engine/tempfile',
]

TARGETS = ['x64', 'arm64']

# The kernel image.
TARGET_TO_KERNEL_IMAGE = dict(zip(
    TARGETS,
    ['multiboot.bin', 'qemu-boot-shim.bin'],
))
ARCHS = ('x86_64', 'aarch64')

# The path under /boot to the runcmds script (which runs tests) in the zircon
# bootfs.
RUNCMDS_BOOTFS_PATH = 'infra/runcmds'

# The PCI address to use for the block device to contain test results. This value
# is somewhat arbitrary, but it works very consistently and appears to be a safe
# PCI address value to use within QEMU.
TEST_FS_PCI_ADDR = '06.0'

# How long to wait (in seconds) before killing the test swarming task if there's
# no output being produced.
TEST_IO_TIMEOUT_SECS = 180

# How long a pending test swarming task waits to be scheduled on a bot.
TEST_EXPIRATION_TIMEOUT_SECS = 600

# This string matches the one in //zircon/system/utest/core/main.c.
CORE_TESTS_SUCCESS_STR = 'core-tests succeeded RZMm59f7zOSs6aZUIXZR'

# Common to all NUC devices: block device path for use by blktest and other
# destructive local storage tests.
NUC_SCRATCH_BLOCK_DEVICE_PATH = '/dev/sys/pci/00:17.0/ahci/sata2/block'

# Key is device_type recipe property.
# Val is a block device path for use by blktest and other destructive local
# storage tests. 'Scratch' here means it can be destroyed by the tests.
# Destructive local storage tests will run on a given device type iff that
# device type is present in this dict.
DEVICE_TYPE_TO_SCRATCH_BLOCK_DEVICE_PATH = {
    'Intel NUC Kit NUC7i5DNHE': NUC_SCRATCH_BLOCK_DEVICE_PATH,
}

CORE_TESTS_TASK_NAME = 'core tests'
BOOTED_TESTS_TASK_NAME = 'booted tests'

# The log level to use for botanist invocations in test tasks. Can be one of
# "fatal", "error", "warning", "info", "debug", or "trace", where "trace" is
# the most verbose, and fatal is the least.
BOTANIST_LOG_LEVEL='debug'

PROPERTIES = {
  'project':
      Property(kind=str, help='Jiri remote manifest project', default=None),
  'manifest': Property(kind=str, help='Jiri manifest to use'),
  'remote': Property(kind=str, help='Remote manifest repository'),
  'target': Property(kind=Enum(*TARGETS), help='Target to build'),
  # This is separate from the gn_args to avoid ugly triple-escaping.
  'variants': Property(kind=List(basestring),
                        help='Variants to use'),
  'gn_args': Property(kind=List(basestring),
                        help='Extra args to pass to GN (except variants, see above)',
                        default=[]),
  'run_tests' : Property(kind=bool, help='Run tests in qemu after building', default=False),
  'runtests_args': Property(kind=str,
                            help='Shell-quoted string to add to the runtests commandline',
                            default=''),
  'use_kvm': Property(kind=bool,
                      help='Whether to use KVM when running tests in QEMU',
                      default=True),
  'device_type': Property(kind=str,
                          help='The type of device to execute tests on',
                          default='QEMU'),
  'run_host_tests': Property(kind=bool,
                             help='Run host tests after building',
                             default=False),
  'gcs_bucket':
     Property(
         kind=str,
         help='GCS bucket for uploading test results',
         default=''),
}


def RunTestsOnHost(api, build_dir):
  """Runs host tests.

  Args:
    build_dir (Path): Path to the build directory.
  Returns:
    A FuchsiaTestResults representing the completed test.
  """
  runtests = build_dir.join('tools', 'runtests')
  host_test_dir = build_dir.join('host_tests')

  # Write test results to the 'host' subdirectory of |results_dir_on_host|
  # so as not to collide with target test results.
  test_results_dir = api.testing.results_dir_on_host.join('host')

  # In order to symbolize host ASan output, the llvm symbolizer must be in
  # one's PATH and the path to the symbolizer must be set as
  # ASAN_SYMBOLIZER_PATH. See the following for documentation:
  # https://clang.llvm.org/docs/AddressSanitizer.html#symbolizing-the-reports
  llvm_symbolizer = api.path['start_dir'].join(
      'zircon', 'prebuilt', 'downloads', 'clang', 'bin', 'llvm-symbolizer')
  with api.context(env={"ASAN_SYMBOLIZER_PATH": llvm_symbolizer}):

    # Allow the runtests invocation to fail without resulting in a step failure.
    # The relevant, individual test failures will be reported during the
    # processing of summary.json - and an early step failure will prevent this.
    api.step(
        'run host tests', [
            runtests,
            '-o',
            api.raw_io.output_dir(leak_to=test_results_dir),
            host_test_dir,
        ],
        ok_ret='any')

  # Extract test results.
  test_results_map = api.step.active_result.raw_io.output_dir
  with api.step.nest('host test results'):
    test_results = api.testing.FuchsiaTestResults(
        env_name="%s-%s" % (api.platform.name, api.platform.bits),
        results_dir=test_results_dir,
        zircon_kernel_log=None,  # We did not run tests on target.
        outputs=test_results_map,
        api=api,
    )
    api.testing.analyze_test_results(test_results)
    return test_results


def IsolateImages(api, build_dir, image_manifest_name, kernel_relpath,
                  zedboot_relpath=None, qemu_kernel_relpath=None,
                  extra_files=()):
  """Isolates a manifest of the images in a build and the images themselves.

  Args:
    build_dir (Path): The zircon build directory.
    image_manifest_name (str): The basename the image manifest to be written
      to the top level of the zircon build directory.
    kernel_relpath (str): The relative path to the kernel image from within the
      build directory.
    zedboot_relpath (str|None): The relative path to a zedboot image from within the
      build directory.
    qemu_kernel_relpath (str|None): The relative path to a QEMU kernel image from
      within the build directory.
    extra_files (seq[str]): Extra paths in the build directory to
      isolate.

  Returns:
    The hash of the isolated files.
  """

  isolated = api.isolated.isolated(build_dir)
  isolated.add_file(build_dir.join(kernel_relpath))

  # Note: Until zircon shares a build directory with the rest of fuchsia and
  # images.json is at our disposal, we synthesize a minimal image manifest.
  images = [
    # Kernel for testing in QEMU.
    {
      'name': 'zircon-a',
      'path': kernel_relpath,
      'bootserver_pave': ['--boot'],
    },
    # Kernel for testing on hardware.
    {
      'name': 'netboot',
      'path': kernel_relpath,
      'bootserver_netboot': ['--boot'],
    },
  ]
  if zedboot_relpath:
    isolated.add_file(build_dir.join(zedboot_relpath))
    images.append(
        {
        'name': 'zircon-r',
        'path': zedboot_relpath,
        }
    )
  if qemu_kernel_relpath:
    isolated.add_file(build_dir.join(qemu_kernel_relpath))
    images.append({
        'name': 'qemu-kernel',
        'path': qemu_kernel_relpath,
    })

  # TODO(crbug.com/917604): Create in a fresh directory once we can isolate a
  # tree of symlinks.
  image_manifest_path = build_dir.join(image_manifest_name)
  images_raw = api.json.dumps(images, indent=2)
  api.file.write_raw('write image manifest', image_manifest_path,
                     images_raw)
  api.step.active_result.presentation.logs[image_manifest_name] = (
      images_raw.splitlines()
  )
  isolated.add_files([image_manifest_path] + list(extra_files))
  return isolated.archive('isolate zircon images')


def RunTestsOnDevice(api, target, build_dir, device_type):
  """Executes Zircon tests on a hardware device.

  Args
    api (recipe_engine.Api): The recipe engine API for this recipe.
    target (str): The zircon target architecture to execute tests on.
    build_dir (Path): Path to the build directory.
    device_type (str): The type of device to run tests on.
  Returns:
    A FuchsiaTestResults representing the completed test.
  """
  output_archive_name = 'out.tar'
  # TODO(crbug.com/917604): An image manifest is to be created in the zircon
  # build directory. Once we can isolate a tree of symlinks, create it in a
  # fresh directory.
  image_manifest_name = 'images-created_by_recipe.json'
  botanist_cmd = [
    './botanist',
    '-level', BOTANIST_LOG_LEVEL,
    'zedboot',
    '-netboot',
    '-images', image_manifest_name,
    '-results-dir', api.testing.results_dir_on_target,
    '-out', output_archive_name,
  ]

  ensure_file = api.cipd.EnsureFile()
  ensure_file.add_package('fuchsia/tools/botanist/linux-amd64',
                          api.testing.botanist_version)

  zedboot_name = None
  if target == 'arm64':
    # Create a Zedboot image for flashing physical hardware.
    # Zedboot can be trivialized as Zircon + netsvc.netboot=true.
    cmdline_file = api.path['cleanup'].join('cmdline.txt')
    # TODO(crbug.com/917604): Create in a fresh directory once we can isolate a
    # tree of symlinks.
    zedboot_name = 'zedboot-created_by_recipe.zbi'
    zedboot_path = build_dir.join(zedboot_name)
    api.file.write_raw(
        name='write cmdline file',
        dest=cmdline_file,
        data='netsvc.netboot=true')
    api.zbi.zbi_path = build_dir.join('tools', 'zbi')
    api.zbi.copy_and_overwrite_cmdline(
        step_name='create zedboot image',
        input_image=build_dir.join('%s.zbi' % target),
        output_image=zedboot_path,
        cmdline_file=cmdline_file)
    # Only use fastboot paths for the Vim2.
    if device_type == 'Khadas Vim2 Max':
      botanist_cmd.extend(['-fastboot', './fastboot'])
      ensure_file.add_package('fuchsia/infra/external/fastboot/linux-amd64',
                            'latest')

  # Botanist args must be added after all flags are set
  botanist_cmd.append('zircon.autorun.boot=/boot/bin/sh+/boot/' + RUNCMDS_BOOTFS_PATH)

  digest = IsolateImages(api, build_dir, image_manifest_name, '%s.zbi' % target,
                         zedboot_relpath=zedboot_name)

  request = api.swarming.task_request().with_name(BOOTED_TESTS_TASK_NAME)
  request = (request.with_slice(0, request[0].
      with_command(botanist_cmd).
      with_isolated(digest).
      with_dimensions(pool='fuchsia.tests', device_type=device_type).
      with_io_timeout_secs(TEST_IO_TIMEOUT_SECS).
      with_execution_timeout_secs(40*60).
      with_expiration_secs(TEST_EXPIRATION_TIMEOUT_SECS).
      with_outputs([output_archive_name]).
      with_cipd_ensure_file(ensure_file),
  ))

  request_metadata = api.swarming.trigger('trigger 1 task', [request])

  output_dir = api.path.mkdtemp('swarming')
  results = api.swarming.collect('collect', tasks=request_metadata,
                                 output_dir=output_dir)
  # This assert just makes sure that we only get 1 result back, as requested.
  # If this assert fails, it indicates a fatal error in our stack.
  assert len(results) == 1
  result = results[0]
  symbolizer_output = api.path['cleanup'].join('symbolizer-output.json')
  symbolize_tool = api.path['start_dir'].join('zircon', 'prebuilt', 'downloads',
                                              'symbolize')
  llvm_symbolizer = api.path['start_dir'].join('zircon', 'prebuilt', 'downloads',
                                               'clang', 'bin', 'llvm-symbolizer')
  with api.step.nest('task results'):
    api.testing.analyze_task_result(
        result,
        build_dir.join("ids.txt"),
        symbolize_tool,
        llvm_symbolizer,
        symbolizer_output,
    )

  # Extract test results.
  test_results_dir = api.testing.results_dir_on_host.join('target')
  with api.context(infra_steps=True):
    api.tar.ensure_tar()
    test_results_map = api.tar.extract(
        step_name='extract results',
        path=result.outputs[output_archive_name],
        directory=api.raw_io.output_dir(leak_to=test_results_dir),
    ).raw_io.output_dir

  # Analyze the test results and report them in the presentation.
  with api.step.nest('booted test results'):
    test_results = api.testing.FuchsiaTestResults(
        env_name=device_type,
        results_dir=test_results_dir,
        zircon_kernel_log=result.output,
        outputs=test_results_map,
        api=api,
        symbolizer_output=symbolizer_output,
    )
    api.testing.analyze_test_results(test_results)
    return test_results

def RunTestsInQEMU(api, target, build_dir, use_kvm):
  """Executes Zircon tests in QEMU on a different machine.

  Args:
    api (recipe_engine.Api): The recipe engine API for this recipe.
    target (str): The zircon target architecture to execute tests on.
    build_dir (Path): Path to the build directory.
    use_kvm (bool): Whether or not to enable KVM with QEMU when testing.

  Returns:
    A FuchsiaTestResults representing the completed test.
  """
  # TODO(crbug.com/917604): An image manifest is to be created in the zircon
  # build directory. Once we can isolate a tree of symlinks, create it in a
  # fresh directory.
  image_manifest_name = 'images-created_by_recipe.json'

  # Generate a MinFS image which will hold test results. This will later be
  # declared as a block device to QEMU and will then be mounted by the
  # runcmds script. The size of the MinFS should be large enough to
  # accomodate all test results and test output. The current size is picked
  # to be able to safely hold test results for quite some time (as of 03/18
  # the space used is very roughly on the order of a megabyte). Having a
  # larger-image-than-necessary isn't a big deal for isolate, which
  # compresses the image before uploading.
  #
  # HACK(crbug.com/917604): Create in a fresh directory one we can isolate a
  # tree of symlinks.
  minfs_image_name = 'output-created_by_recipe.fs'
  minfs_image = build_dir.join(minfs_image_name)
  api.minfs.create(minfs_image, '1G', name='create minfs image')

  # Generate the botanist QEMU commands.
  base_botanist_cmd = [
    './botanist',
    '-level', BOTANIST_LOG_LEVEL,
    'qemu',
    '-qemu-dir', './qemu/bin',
    '-images', image_manifest_name,
    '-arch', target,
  ] # yapf: disable
  if use_kvm:
    base_botanist_cmd.append('-use-kvm')

  core_tests_botanist_cmd = base_botanist_cmd

  booted_tests_botanist_cmd = base_botanist_cmd + [
      '-minfs', minfs_image_name,
      '-pci-addr', TEST_FS_PCI_ADDR,
      # On boot, execute the RUNCMDS script.
      'zircon.autorun.boot=/boot/bin/sh+/boot/%s' % RUNCMDS_BOOTFS_PATH,
  ] # yapf: disable

  core_digest = IsolateImages(api, build_dir, image_manifest_name, 'core-tests-%s.zbi' % target,
                         qemu_kernel_relpath=TARGET_TO_KERNEL_IMAGE[target],
                         extra_files=(minfs_image,))
  booted_digest = IsolateImages(api, build_dir, image_manifest_name, '%s.zbi' % target,
                         qemu_kernel_relpath=TARGET_TO_KERNEL_IMAGE[target],
                         extra_files=(minfs_image,))
  # Trigger two tasks: one that runs the core tests in place of userspace at
  # boot and one that runs tests in the standard way with runtests and
  # the runcmds script.
  requests = [
    ConstructTestTaskRequest(
        api=api,
        name=CORE_TESTS_TASK_NAME,
        cmd=core_tests_botanist_cmd,
        target=target,
        use_kvm=use_kvm,
        isolated_hash=core_digest,
        timeout_secs=10*60, # 10 minute hard timeout.
    ),
    ConstructTestTaskRequest(
        api=api,
        name=BOOTED_TESTS_TASK_NAME,
        cmd=booted_tests_botanist_cmd,
        target=target,
        use_kvm=use_kvm,
        isolated_hash=booted_digest,
        outputs=[minfs_image_name],
        timeout_secs=40*60, # 40 minute hard timeout.
    ),
  ]

  request_metadata = api.swarming.trigger('trigger 2 tasks', requests)

  output_dir = api.path.mkdtemp('swarming')
  results = api.swarming.collect('collect',
                                 tasks=request_metadata,
                                 output_dir=output_dir)

  results_map = {r.name: r for r in results}

  # Analyze core tests results.
  symbolizer_output = api.path['cleanup'].join('symbolizer-output.json')
  symbolize_tool = api.path['start_dir'].join('zircon', 'prebuilt', 'downloads',
                                              'symbolize')
  llvm_symbolizer = api.path['start_dir'].join('zircon', 'prebuilt', 'downloads',
                                               'clang', 'bin', 'llvm-symbolizer')
  with api.step.nest('core tests task results'):
    api.testing.analyze_task_result(
        results_map[CORE_TESTS_TASK_NAME],
        build_dir.join("ids.txt"),
        symbolize_tool,
        llvm_symbolizer,
        symbolizer_output,
    )

  # Because of the way these tests run (they are the only user-mode process in
  # the system, and then the system shuts down) we can't collect an exit code or
  # nicely structured output, so we have to search the output for a hard-coded
  # string to detect success.
  if CORE_TESTS_SUCCESS_STR not in results_map[CORE_TESTS_TASK_NAME].output:
    raise StepFailure(
        'Did not find string "%s" in kernel log, so assuming core tests '
        'failed.' % CORE_TESTS_SUCCESS_STR)

  # Analyze booted tests results just like the fuchsia recipe module does.
  booted_result = results_map[BOOTED_TESTS_TASK_NAME]
  symbolize_tool = api.path['start_dir'].join('zircon', 'prebuilt', 'downloads',
                                              'symbolize')
  llvm_symbolizer = api.path['start_dir'].join('zircon', 'prebuilt', 'downloads',
                                               'clang', 'bin', 'llvm-symbolizer')
  with api.step.nest('booted tests task results'):
    api.testing.analyze_task_result(
        booted_result,
        build_dir.join("ids.txt"),
        symbolize_tool,
        llvm_symbolizer,
        symbolizer_output,
    )

  # Extract test results from the MinFS image.
  test_results_dir = api.testing.results_dir_on_host.join('target')
  test_results_map = api.minfs.copy_image(
      step_name='extract results',
      image_path=booted_result.outputs[minfs_image_name],
      out_dir=test_results_dir,
  ).raw_io.output_dir

  # Analyze the test results and report them in the presentation.
  with api.step.nest('booted test results'):
    test_results = api.testing.FuchsiaTestResults(
        env_name='QEMU',
        results_dir=test_results_dir,
        zircon_kernel_log=booted_result.output,
        outputs=test_results_map,
        api=api,
        symbolizer_output=symbolizer_output,
    )
    api.testing.analyze_test_results(test_results)
    return test_results

def ConstructTestTaskRequest(api, name, cmd, target, use_kvm, isolated_hash,
                             outputs=[], timeout_secs=60*60):
  """ConstructTestTaskRequest returns a task request to execute on a remote
  machine.

  The remote machine is guaranteed to have QEMU and botanist installed

  Args:
    api: Recipe engine API object.
    name (str): Name of the task.
    cmd (seq[str]): The command to execute with each argument as a separate
      list entry.
    target (str): The target architecture to execute tests for.
    use_kvm (bool): Whether or not a bot with KVM should be requested for the
      task.
    isolated_hash (str): A digest of the isolated containing the build
      artifacts.
    outputs (list(str)): Optional list of relative paths to output files on the
      target machine which will be isolated and returned back to the machine
      executing this recipe.
    timeout_secs (int): The amount of seconds the task should run for before
      timing out.

  Returns:
    The swarming task request (api.swarming.TaskRequest).
  """
  # If we're not using KVM, we'll be executing on an x86 machine, so we need to
  # make sure we're dropping in the correct binaries.
  if not use_kvm:
    cipd_arch = 'amd64'
  else:
    cipd_arch = {
      'arm64': 'arm64',
      'x64': 'amd64',
    }[target]

  dimensions = {
    'pool': 'fuchsia.tests',
    'os':   'Debian',
  }
  if use_kvm:
    dimensions['cpu'] = target
    dimensions['kvm'] = '1'
  else:
    # If we're not using KVM, we should use our x86 testers since we'll be in
    # full emulation mode anyway, and our arm64 resources are much fewer in
    # number.
    dimensions['cpu'] = 'x64'

  ensure_file = api.cipd.EnsureFile()
  ensure_file.add_package('fuchsia/qemu/linux-%s' % cipd_arch,
                          api.testing.qemu_version, subdir='qemu')
  ensure_file.add_package('fuchsia/tools/botanist/linux-%s' % cipd_arch,
                          api.testing.botanist_version)

  request = api.swarming.task_request().with_name(name)
  return (request.with_slice(0, request[0].
    with_command(cmd).
    with_isolated(isolated_hash).
    with_dimensions(**dimensions).
    with_execution_timeout_secs(timeout_secs).
    with_expiration_secs(TEST_EXPIRATION_TIMEOUT_SECS).
    with_io_timeout_secs(TEST_IO_TIMEOUT_SECS).
    with_outputs(outputs).
    with_cipd_ensure_file(ensure_file)
  ))

def _BlockDeviceTestExtraUserManifestLines(api, tmp_dir, block_device_path):
  extra_user_manifest_entries = {}
  # Tuple of (test name, command).
  commands = [
      ('blktest', 'blktest -d %s' % block_device_path),
      ('fs-test-minfs',
          '/boot/test/fs/fs-test -f minfs -d %s' % block_device_path),
      # value for -c is block count, should be small enough to let the test run
      # in < 30 seconds.
      ('iochk', 'iochk -c 16384 --live-dangerously %s' % block_device_path)]
  for name, command in commands:
    test_sh = ['#!/boot/bin/sh',
               command,
               'TEST_EXIT_CODE="$?"',
               'if [ "$TEST_EXIT_CODE" -ne 0 ]; then',
               # lsblk output may be useful to debug.
               '  echo "lsblk output:"',
               '  lsblk',
               '  exit "$TEST_EXIT_CODE"',
               'fi']
    test_sh_basename = '%s.sh' % name
    test_sh_path = tmp_dir.join(test_sh_basename)
    api.file.write_text(
        'write %s_sh' % name, test_sh_path, '\n'.join(test_sh))
    api.step.active_result.presentation.logs[test_sh_basename] = test_sh
    # Put it under test/fs/ so that runtests finds it. See kDefaultTestDirs in
    # runtests.
    extra_user_manifest_entries['test/fs/%s' % test_sh_basename] = test_sh_path

  return extra_user_manifest_entries


def Build(api, target, variants, gn_args, src_dir, test_cmd, needs_blkdev,
          device_type, cipd_dir):
  """Builds zircon and returns a path to the build output directory."""
  # Generate runcmds script to drive tests.
  tmp_dir = api.path['cleanup'].join('zircon_tmp')
  api.file.ensure_directory('makedirs tmp', tmp_dir)
  runcmds_path = tmp_dir.join('runcmds')
  # In the use_isolate case, we need to mount a block device to write test
  # results and test output to. Thus, the runcmds script must:
  results_dir_on_target = api.testing.results_dir_on_target
  runcmds = [
    # 1. Make a test directory.
    'mkdir %s' % results_dir_on_target,
  ]
  if needs_blkdev:
    # If we need a block device to get test output off Fuchsia, then we need
    # to mount a MinFS image which we'll declare as a block device to QEMU at
    # PCI address TEST_FS_PCI_ADDR.
    #
    # This topological path is the path on the device to the MinFS image as a
    # raw block device.
    device_topological_path = '/dev/sys/pci/00:%s/virtio-block/block' % TEST_FS_PCI_ADDR
    runcmds.extend([
      # 2. Wait for devmgr to bring up the MinFS test output image (max
      # <timeout> ms).
      'waitfor class=block topo=%s timeout=60000' % device_topological_path,
      # 3. Mount the block device to the new test directory.
      'mount %s %s' % (device_topological_path, results_dir_on_target),
      # 4. Execute the desired test command.
      test_cmd,
      # 5. Unmount and poweroff.
      'umount %s' % results_dir_on_target,
      'dm poweroff',
    ])
  else:
    # If we don't need a block device, just run the tests and wait for
    # something to copy the test results off. Note that in this case we do not
    # power off the device (via `dm poweroff`).
    runcmds.extend([test_cmd])
  api.file.write_text('write runcmds', runcmds_path, '\n'.join(runcmds))
  api.step.active_result.presentation.logs['runcmds.sh'] = runcmds

  manifest = {RUNCMDS_BOOTFS_PATH: runcmds_path}

  # Unfortuantely there's currently no way for the test to discover the block
  # device to use on its own, so we have to construct this script here, once we
  # know what device type we're using. See IN-459 for discussion.
  block_device_path = DEVICE_TYPE_TO_SCRATCH_BLOCK_DEVICE_PATH.get(device_type)
  if block_device_path:
    manifest.update(_BlockDeviceTestExtraUserManifestLines(api, tmp_dir, block_device_path))

  gn_args.extend(['use_goma=true', 'goma_dir="%s"' % api.goma.goma_dir]),

  if variants:
    gn_args.append('variants=[%s]' % ', '.join(['"%s"' % v for v in variants]))

  if 'thinlto' in variants:
    gn_args.append('thinlto_cache_dir="%s"' % api.path['cache'].join('thinlto'))

  build_dir = src_dir.join('build-%s' % target)

  with api.step.nest('build'):
    # Build zircon.
    with api.goma.build_with_goma(), api.context(cwd=src_dir):
      api.gn('gen', build_dir, '--args=%s' % ' '.join(gn_args))
      api.ninja(
          build_dir=build_dir,
          targets=[target, 'core-tests-%s' % target, 'tools', 'legacy-host_tests'],
          job_count=api.goma.jobs,
          verbose=True)

    # Overwrite the ZBI with the extra manifest
    zbi_name = '%s.zbi' % target
    api.zbi.zbi_path = build_dir.join('tools', 'zbi')
    api.zbi.copy_and_extend(
        step_name='create test zbi',
        input_image=build_dir.join(zbi_name),
        output_image=build_dir.join(zbi_name),
        manifest=manifest,
    )

  # Return the location of the build artifacts.
  return build_dir


def RunSteps(api, project, manifest, remote, target, variants, gn_args,
             use_kvm, run_tests, runtests_args, device_type, run_host_tests,
             gcs_bucket):
  api.goma.ensure_goma()
  with api.step.nest('ensure packages'):
    cipd_dir = api.path['start_dir'].join('cipd')
    pkgs = api.cipd.EnsureFile()
    with api.context(infra_steps=True):
      pkgs.add_package('gn/gn/${platform}', 'git_revision:2349dc4e9609d43c552b648b05ec83a777076492')
      pkgs.add_package('infra/ninja/${platform}', 'version:1.8.2')
      api.cipd.ensure(cipd_dir, pkgs)

  api.ninja.set_path(cipd_dir.join('ninja'))
  api.gn.set_path(cipd_dir.join('gn'))

  with api.context(infra_steps=True):
    assert manifest
    assert remote
    api.checkout.fuchsia_with_options(
        path=api.path['start_dir'],
        build=api.buildbucket.build,
        manifest=manifest,
        remote=remote,
        project=project,
    )

  with api.step.nest('validate checkout'):
    api.python(
        'validate FIDL namespaces',
        api.path['start_dir'].join('scripts', 'style',
                                   'verify-fidl-libraries.py'),
        args=['--layer', 'zircon'])

  src_dir = api.path['start_dir'].join('zircon')
  build_dir = Build(
      api=api,
      target=target,
      variants=variants,
      gn_args=gn_args,
      src_dir=src_dir,
      test_cmd='runtests -o %s %s' % (
          api.testing.results_dir_on_target,
          runtests_args,
      ),
      needs_blkdev=(device_type == 'QEMU'),
      device_type=device_type,
      cipd_dir=cipd_dir,
  )


  if run_tests:
    if device_type == 'QEMU':
      # The MinFS tool is generated during the Zircon build, so only after we
      # build may we set the recipe module's tool path.
      api.minfs.minfs_path = build_dir.join('tools', 'minfs')

      # Execute tests.
      test_results = RunTestsInQEMU(api, target, build_dir, use_kvm)
    else:
      test_results = RunTestsOnDevice(api, target, build_dir, device_type)
    if gcs_bucket and not api.properties.get('tryjob'):
      llvm_profdata = api.path['start_dir'].join('zircon', 'prebuilt', 'downloads',
                                                 'clang', 'bin', 'llvm-profdata')
      llvm_cov = api.path['start_dir'].join('zircon', 'prebuilt', 'downloads',
                                            'clang', 'bin', 'llvm-cov')
      ids_txt = build_dir.join('ids.txt')
      test_results.upload_results(
          gcs_bucket=gcs_bucket,
          process_coverage_data=('profile' in variants),
          llvm_profdata=llvm_profdata,
          llvm_cov=llvm_cov,
          ids_txt=ids_txt,
      )
    test_results.raise_failures()
  if run_host_tests:
    test_results = RunTestsOnHost(api, build_dir)
    test_results.raise_failures()


def GenTests(api):
  ci_build = api.buildbucket.ci_build(
    git_repo='https://fuchsia.googlesource.com/zircon',
  )
  try_build = api.buildbucket.try_build(
    git_repo='https://fuchsia.googlesource.com/zircon',
  )

  # Step test data for triggering the booted tests task.
  qemu_trigger_data = api.step_data(
      'trigger 2 tasks',
      api.swarming.trigger(task_names=[
          CORE_TESTS_TASK_NAME, BOOTED_TESTS_TASK_NAME,
      ]),
  )

  device_trigger_data = api.step_data(
      'trigger 1 task',
      api.swarming.trigger(task_names=[
          BOOTED_TESTS_TASK_NAME,
      ]),
  )

  core_task_result = api.swarming.task_result(
      id='0',
      name=CORE_TESTS_TASK_NAME,
      output=CORE_TESTS_SUCCESS_STR,
      outputs=['output-created_by_recipe.fs']
  )
  # This task should trigger a failure because its output does not contain
  # CORE_TESTS_SUCCESS_STR
  failed_core_task_result = api.swarming.task_result(
      id='0',
      name=CORE_TESTS_TASK_NAME,
      output='not success',
  )
  booted_qemu_task_result = api.swarming.task_result(
      id='1',
      name=BOOTED_TESTS_TASK_NAME,
      outputs=['output-created_by_recipe.fs'],
  )
  booted_device_task_result = api.swarming.task_result(
      id='1',
      name=BOOTED_TESTS_TASK_NAME,
      outputs=['out.tar'],
  )

  qemu_collect_data = api.step_data('collect', api.swarming.collect(
      task_results=[core_task_result, booted_qemu_task_result]))
  failed_core_test_collect_data = api.step_data('collect', api.swarming.collect(
      task_results=[failed_core_task_result, booted_qemu_task_result]))
  device_collect_data = api.step_data('collect', api.swarming.collect(
      task_results=[booted_device_task_result]))

  qemu_test_data = (
    qemu_trigger_data + qemu_collect_data + api.fuchsia.test_step_data()
  )
  failed_core_test_data = qemu_trigger_data + failed_core_test_collect_data
  device_test_data = (
    device_trigger_data + device_collect_data + api.fuchsia.test_step_data()
  )


  yield (api.test('ci_arm64') +
      ci_build +
      api.properties(project='zircon',
                     manifest='manifest',
                     remote='https://fuchsia.googlesource.com/zircon',
                     target='arm64',
                     variants=['gcc'],
                     run_tests=True) +
      qemu_test_data)
  yield (api.test('ci_arm64_nokvm') +
      ci_build +
      api.properties(project='zircon',
                     manifest='manifest',
                     remote='https://fuchsia.googlesource.com/zircon',
                     target='arm64',
                     variants=['gcc'],
                     use_kvm=False,
                     run_tests=True) +
      qemu_test_data)
  yield (api.test('ci_host_tests') +
      ci_build +
      api.properties(project='zircon',
                     manifest='manifest',
                     remote='https://fuchsia.googlesource.com/zircon',
                     target='x64',
                     variants=['gcc'],
                     run_host_tests=True))
  yield (api.test('ci_host_and_target_tests') +
      ci_build +
      api.properties(project='zircon',
                     manifest='manifest',
                     remote='https://fuchsia.googlesource.com/zircon',
                     target='x64',
                     variants=['gcc'],
                     run_tests=True,
                     run_host_tests=True) +
      qemu_test_data)
  yield (api.test('ci_x86') +
      ci_build +
      api.properties(project='zircon',
                     manifest='manifest',
                     remote='https://fuchsia.googlesource.com/zircon',
                     target='x64',
                     variants=['gcc'],
                     run_tests=True) +
      qemu_test_data)
  yield (api.test('ci_x86_with_args') +
      ci_build +
      api.properties(project='zircon',
                     manifest='manifest',
                     remote='https://fuchsia.googlesource.com/zircon',
                     target='x64',
                     runtests_args='-L',
                     variants=['gcc'],
                     run_tests=True) +
      qemu_test_data)
  yield (api.test('ci_x86_nokvm') +
      ci_build +
      api.properties(project='zircon',
                     manifest='manifest',
                     remote='https://fuchsia.googlesource.com/zircon',
                     target='x64',
                     variants=['gcc'],
                     use_kvm=False,
                     run_tests=True) +
      qemu_test_data)

  yield (api.test('ci_device_Intel_NUC_Kit_NUC7i5DNHE') +
      ci_build +
      api.properties(project='zircon',
                      manifest='manifest',
                      remote='https://fuchsia.googlesource.com/zircon',
                      target='x64',
                      variants=['gcc'],
                      device_type='Intel NUC Kit NUC7i5DNHE',
                      run_tests=True) +
      device_test_data)

  yield (api.test('ci_device_Khadas_Vim2_Max') +
      ci_build +
      api.properties(project='zircon',
                      manifest='manifest',
                      remote='https://fuchsia.googlesource.com/zircon',
                      target='arm64',
                      variants=['gcc'],
                      device_type='Khadas Vim2 Max',
                      run_tests=True) +
      device_test_data)

  yield (api.test('asan') +
      ci_build +
     api.properties(project='zircon',
                    manifest='manifest',
                    remote='https://fuchsia.googlesource.com/zircon',
                    target='x64',
                    variants=['asan'],
                    run_tests=True) +
      qemu_test_data)
  yield (api.test('lto') +
     api.properties(project='zircon',
                    manifest='manifest',
                    remote='https://fuchsia.googlesource.com/zircon',
                    target='x64',
                    variants=['lto'],
                    run_tests=True) +
      qemu_test_data)
  yield (api.test('thinlto') +
     ci_build +
     api.properties(project='zircon',
                    manifest='manifest',
                    remote='https://fuchsia.googlesource.com/zircon',
                    target='x64',
                    variants=['thinlto'],
                    run_tests=True) +
      qemu_test_data)
  yield (api.test('profile') +
     ci_build +
     api.properties(project='zircon',
                    manifest='manifest',
                    remote='https://fuchsia.googlesource.com/zircon',
                    target='x64',
                    variants=['profile'],
                    run_tests=True,
                    gcs_bucket='fuchsia-build') +
      qemu_test_data)
  yield (api.test('cq_try') +
     try_build +
     api.properties.tryserver(
         project='zircon',
         manifest='manifest',
         remote='https://fuchsia.googlesource.com/zircon',
         target='x64',
         variants=['clang'],
         run_tests=True) +
      qemu_test_data)
  yield (api.test('no_run_tests') +
     try_build +
     api.properties.tryserver(
         project='zircon',
         manifest='manifest',
         remote='https://fuchsia.googlesource.com/zircon',
         target='x64',
         variants=['clang']))
  yield (api.test('debug_buildonly') +
     try_build +
     api.properties.tryserver(
         project='zircon',
         manifest='manifest',
         remote='https://fuchsia.googlesource.com/zircon',
         target='x64',
         variants=['clang'],
         gn_args=['opt_level = -1']))

  yield (api.test('ci_core_test_failure') +
      ci_build +
      api.properties(project='zircon',
                     manifest='manifest',
                     remote='https://fuchsia.googlesource.com/zircon',
                     target='x64',
                     variants=['clang'],
                     run_tests=True) +
      failed_core_test_data)
