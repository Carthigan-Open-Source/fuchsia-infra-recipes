# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for running zircon host and core tests.

This recipe is legacy and is a stripped-down version of one that used to build
the standalone zircon build and run all of its tests.

BLD-542 tracks having the zircon build provide metadata for the host tests
through to the fuchsia build, at which point the host test logic can be removed
from here.

Moreover, IN-1420 tracks the migration of the core test logic to a more general
recipe, at which point the core test logic may be removed.

When both of these issues are resolved, this recipe may be deleted outright.
"""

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
TARGET_TO_KERNEL_IMAGE = dict(
    zip(
        TARGETS,
        ['multiboot.bin', 'qemu-boot-shim.bin'],
    ))

# How long to wait (in seconds) before killing the test swarming task if there's
# no output being produced.
TEST_IO_TIMEOUT_SECS = 180

# How long a pending test swarming task waits to be scheduled on a bot.
TEST_EXPIRATION_TIMEOUT_SECS = 600

# This string matches the one in //zircon/system/utest/core/main.c.
CORE_TESTS_SUCCESS_STR = 'core-tests succeeded RZMm59f7zOSs6aZUIXZR'

CORE_TESTS_TASK_NAME = 'core tests'

# The log level to use for botanist invocations in test tasks. Can be one of
# "fatal", "error", "warning", "info", "debug", or "trace", where "trace" is
# the most verbose, and fatal is the least.
BOTANIST_LOG_LEVEL = 'debug'

PROPERTIES = {
    'project':
        Property(kind=str, help='Jiri remote manifest project', default=None),
    'manifest':
        Property(kind=str, help='Jiri manifest to use'),
    'remote':
        Property(kind=str, help='Remote manifest repository'),
    'target':
        Property(kind=Enum(*TARGETS), help='Target to build'),
    'variants':
        Property(kind=List(basestring), help='Variants to use'),
    'run_host_tests':
        Property(
            kind=bool,
            help='Whether to run host tests; if false core tests will be run',
            default=False),
}


def PrebuiltPath(api, checkout_root, *path):
  """Returns the Path to the host-platform subdir under the given subdirs."""
  path = list(path)
  path.append('{os}-{arch}'.format(
      os=api.platform.name,
      arch={'intel': 'x64'}[api.platform.arch],
  ))
  return checkout_root.join('prebuilt', *path)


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
  llvm_symbolizer = PrebuiltPath(api, api.path['start_dir'], 'third_party',
                                 'clang').join('bin', 'llvm-symbolizer')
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


def RunCoreTestsInQEMU(api, target, build_dir):
  """Executes Zircon tests in QEMU on a different machine.

  Args:
    api (recipe_engine.Api): The recipe engine API for this recipe.
    target (str): The zircon target architecture to execute tests on.
    build_dir (Path): Path to the build directory.

  Returns:
    A FuchsiaTestResults representing the completed test.
  """
  core_tests_zbi_name = 'core-tests-%s.zbi' % target
  qemu_kernel_name = TARGET_TO_KERNEL_IMAGE[target]

  isolate_tree = api.file.symlink_tree(root=api.path.mkdtemp('isolate'))
  for image_name in [core_tests_zbi_name, qemu_kernel_name]:
    isolate_tree.register_link(
        target=build_dir.join(image_name),
        linkname=isolate_tree.root.join(image_name))
  isolate_tree.create_links('create tree of images')

  # Note: Until zircon shares a build directory with the rest of fuchsia and
  # images.json is at our disposal, we synthesize a minimal image manifest.
  images = [
      {
          'name': 'zircon-a',
          'path': core_tests_zbi_name,
          'bootserver_pave': ['--boot'],
      },
      {
          'name': 'qemu-kernel',
          'path': qemu_kernel_name,
      },
  ]
  image_manifest_name = 'images.json'
  image_manifest_path = isolate_tree.root.join(image_manifest_name)
  api.file.write_json(
      'write image manifest', image_manifest_path, images, indent=2)

  isolated = api.isolated.isolated(isolate_tree.root)
  isolated.add_dir(isolate_tree.root)
  isolated_hash = isolated.archive('isolate zircon images')

  cmd = [
    './botanist',
    '-level', BOTANIST_LOG_LEVEL,
    'qemu',
    '-qemu-dir', './qemu/bin',
    '-images', image_manifest_name,
    '-arch', target,
    '-use-kvm'
  ] # yapf: disable

  dimensions = {
      'pool': 'fuchsia.tests',
      'os': 'Debian',
      'cpu': target,
      'kvm': '1'
  }

  ensure_file = api.cipd.EnsureFile()
  ensure_file.add_package(
      'fuchsia/third_party/qemu/${platform}',
      api.testing.qemu_version,
      subdir='qemu')
  ensure_file.add_package('fuchsia/tools/botanist/${platform}',
                          api.testing.botanist_version)

  request = api.swarming.task_request().with_name(CORE_TESTS_TASK_NAME)
  request = (request.with_slice(0, request[0].
      with_command(cmd).
      with_isolated(isolated_hash).
      with_dimensions(**dimensions).
      with_execution_timeout_secs(10 * 60).  # 10 minute hard timeout
      with_expiration_secs(TEST_EXPIRATION_TIMEOUT_SECS).
      with_io_timeout_secs(TEST_IO_TIMEOUT_SECS).
      with_cipd_ensure_file(ensure_file))
  ) # yapf: disable

  request_metadata = api.swarming.trigger('trigger core tests', [request])

  output_dir = api.path.mkdtemp('swarming')
  results = api.swarming.collect(
      'collect', tasks=request_metadata, output_dir=output_dir)

  # Analyze core tests results.
  symbolizer_output = api.path['cleanup'].join('symbolizer-output.json')
  symbolize_tool = PrebuiltPath(api, api.path['start_dir'], 'tools',
                                'symbolize').join('symbolize')
  clang_dir = PrebuiltPath(api, api.path['start_dir'], 'third_party', 'clang')
  llvm_symbolizer = clang_dir.join('bin', 'llvm-symbolizer')
  build_id_dirs = (
      build_dir.join('.build-id'),
      clang_dir.join('lib', 'debug', '.build-id'),
  )
  with api.step.nest('core tests task results'):
    api.testing.analyze_task_result(
        result=results[0],
        build_id_dirs=build_id_dirs,
        symbolize_tool=symbolize_tool,
        llvm_symbolizer=llvm_symbolizer,
        symbolizer_output=symbolizer_output,
    )

  # Because of the way these tests run (they are the only user-mode process in
  # the system, and then the system shuts down) we can't collect an exit code or
  # nicely structured output, so we have to search the output for a hard-coded
  # string to detect success.
  if CORE_TESTS_SUCCESS_STR not in results[0].output:
    raise StepFailure(
        'Did not find string "%s" in kernel log, so assuming core tests '
        'failed.' % CORE_TESTS_SUCCESS_STR)


def RunSteps(api, project, manifest, remote, target, variants, run_host_tests):
  api.goma.ensure()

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

  api.ninja.set_path(api.path['start_dir'].join('buildtools', 'ninja'))
  api.gn.set_path(api.path['start_dir'].join('buildtools', 'gn'))

  src_dir = api.path['start_dir'].join('zircon')
  gn_args = ['use_goma=true', 'goma_dir="%s"' % api.goma.goma_dir]

  if variants:
    gn_args.append('variants=[%s]' % ', '.join(['"%s"' % v for v in variants]))

  build_dir = src_dir.join('build-%s' % target)

  with api.step.nest('build'):
    # Build zircon.
    if run_host_tests:
      ninja_targets = ['tools', 'legacy-host_tests']
    else:
      ninja_targets = ['core-tests-%s' % target]

    with api.goma.build_with_goma(), api.context(cwd=src_dir):
      api.gn('gen', build_dir, '--args=%s' % ' '.join(gn_args))
      api.ninja(
          build_dir=build_dir,
          targets=ninja_targets,
          job_count=api.goma.jobs,
          verbose=True)

  if run_host_tests:
    test_results = RunTestsOnHost(api, build_dir)
    test_results.raise_failures()
  else:
    RunCoreTestsInQEMU(api, target, build_dir)


def GenTests(api):
  ci_build = api.buildbucket.ci_build(
      git_repo='https://fuchsia.googlesource.com/fuchsia',)

  # Step test data for triggering the booted tests task.
  qemu_trigger_data = api.step_data(
      'trigger core tests',
      api.swarming.trigger(task_names=[
          CORE_TESTS_TASK_NAME,
      ]),
  )

  core_task_result = api.swarming.task_result(
      id='0', name=CORE_TESTS_TASK_NAME, output=CORE_TESTS_SUCCESS_STR)
  # This task should trigger a failure because its output does not contain
  # CORE_TESTS_SUCCESS_STR
  failed_core_task_result = api.swarming.task_result(
      id='0',
      name=CORE_TESTS_TASK_NAME,
      output='not success',
  )

  qemu_collect_data = api.step_data(
      'collect', api.swarming.collect(task_results=[core_task_result]))
  failed_core_test_collect_data = api.step_data(
      'collect', api.swarming.collect(task_results=[failed_core_task_result]))

  core_test_data = qemu_trigger_data + qemu_collect_data
  failed_core_test_data = qemu_trigger_data + failed_core_test_collect_data

  yield (api.test('core_tests-arm64') + ci_build + api.properties(
      project='zircon',
      manifest='manifest',
      remote='https://fuchsia.googlesource.com/fuchsia',
      target='arm64',
      variants=['clang']) + core_test_data)
  yield (api.test('core_tests-x64') + ci_build + api.properties(
      project='zircon',
      manifest='manifest',
      remote='https://fuchsia.googlesource.com/fuchsia',
      target='x64',
      variants=['clang']) + core_test_data)
  yield (api.test('core_tests-x64-failure') + ci_build + api.properties(
      project='zircon',
      manifest='manifest',
      remote='https://fuchsia.googlesource.com/fuchsia',
      target='x64',
      variants=['clang'],
  ) + failed_core_test_data)
  yield (api.test('host_tests') + ci_build + api.properties(
      project='zircon',
      manifest='manifest',
      remote='https://fuchsia.googlesource.com/fuchsia',
      target='x64',
      variants=['clang'],
      run_host_tests=True))
