# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for running zbi tests."""

import copy
import os

from recipe_engine.config import Enum, List
from recipe_engine.recipe_api import Property

DEPS = [
    'infra/build',
    'infra/checkout',
    'infra/testing',
    'recipe_engine/buildbucket',
    'recipe_engine/cipd',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/isolated',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/platform',
    'recipe_engine/properties',
    'recipe_engine/step',
    'recipe_engine/swarming',
]

TARGETS = ['x64', 'arm64']

# How long to wait (in seconds) before killing the test swarming task if there's
# no output being produced.
TEST_IO_TIMEOUT_SECS = 180

# How long a pending test swarming task waits to be scheduled on a bot.
# We should never expire a test task.  This is currently 5 hours, but
# should be treated as infinite.
TEST_EXPIRATION_TIMEOUT_SECS = 18000

# How long the test is allowed to run before swarming kills it.
TEST_EXECUTION_TIMEOUT_SECS = 600

QEMU_KERNEL_NAME = 'qemu-kernel'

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
    'target_cpu':
        Property(kind=Enum(*TARGETS), help='Target to build'),
    'variants':
        Property(kind=List(basestring), help='Variants to use'),
}


def PrebuiltPath(api, checkout_root, *path):
  """Returns the Path to the host-platform subdir under the given subdirs."""
  path = list(path)
  path.append('{os}-{arch}'.format(
      os=api.platform.name,
      arch={'intel': 'x64'}[api.platform.arch],
  ))
  return checkout_root.join('prebuilt', *path)


def CreateQEMURequest(api, task_name, zbi_test, gn_results):
  isolate_tree = api.file.symlink_tree(root=api.path.mkdtemp('isolate'))
  isolate_tree.register_link(
      target=gn_results.fuchsia_build_dir.join(zbi_test['path']),
      linkname=isolate_tree.root.join(os.path.basename(zbi_test['path'])))

  qemu_kernel = [
      image for image in gn_results.image_manifest
      if image['name'] == QEMU_KERNEL_NAME
  ][0]
  isolate_tree.register_link(
      target=gn_results.fuchsia_build_dir.join(qemu_kernel['path']),
      linkname=isolate_tree.root.join(qemu_kernel['name']))
  isolate_tree.create_links('create tree of images')

  # Necessary because kernel paths start with ".." to get from
  # fuchsia_build_dir to zircon_build_dir. This ".." will cause problems
  # inside jobs.
  qemu_kernel = copy.deepcopy(qemu_kernel)
  qemu_kernel['path'] = qemu_kernel['name']

  zbi_test = copy.deepcopy(zbi_test)
  # TODO(IN-1420) botanist expects test to be named 'zircon-a'
  zbi_test['name'] = 'zircon-a'
  zbi_test['path'] = os.path.basename(zbi_test['path'])

  image_manifest_name = 'images.json'
  image_manifest_path = isolate_tree.root.join(image_manifest_name)
  image_manifest = [zbi_test, qemu_kernel]
  api.file.write_json(
      'write image manifest', image_manifest_path, image_manifest, indent=2)

  isolated = api.isolated.isolated(isolate_tree.root)
  isolated.add_dir(isolate_tree.root)
  isolated_hash = isolated.archive('isolate images')

  ensure_file = api.cipd.EnsureFile()
  ensure_file.add_package(
      'fuchsia/third_party/qemu/${platform}',
      api.testing.qemu_version,
      subdir='qemu')
  ensure_file.add_package('fuchsia/infra/botanist/${platform}',
                          api.testing.botanist_version)

  dimensions = {
      'pool': 'fuchsia.tests',
      'os': 'Debian',
      'cpu': zbi_test['cpu'],
      'kvm': '1',
  }

  cmd = [
      './botanist',
      '-level', BOTANIST_LOG_LEVEL,
      'qemu',
      '-qemu-dir', './qemu/bin',
      '-images', image_manifest_name,
      '-arch', zbi_test['cpu'],
      '-use-kvm',
  ]  # yapf: disable

  request = api.swarming.task_request().with_name(task_name)
  return request.with_slice(0, request[0]
      .with_command(cmd)
      .with_isolated(isolated_hash)
      .with_dimensions(**dimensions)
      .with_execution_timeout_secs(TEST_EXECUTION_TIMEOUT_SECS)
      .with_expiration_secs(TEST_EXPIRATION_TIMEOUT_SECS)
      .with_io_timeout_secs(TEST_IO_TIMEOUT_SECS)
      .with_cipd_ensure_file(ensure_file)
  )  # yapf: disable


def RunSteps(api, project, manifest, remote, target_cpu, variants):
  """Builds and executes Zircon tests in QEMU on a different machine."""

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

  with api.step.nest('build'):
    gn_results = api.build.gen(
        checkout_root=api.path['start_dir'],
        fuchsia_build_dir=api.path['start_dir'].join('out', 'default'),
        target=target_cpu,
        build_type='debug',
        product='products/bringup.gni',
        variants=variants,
        # This forces GN to enter //garnet/tests/zircon/BUILD.gn, which
        # is necessary in order to generate the zbi test build API.
        packages=["//garnet/tests/zircon:zbi_tests"],
    )

    api.build.ninja(
        checkout_root=api.path['start_dir'],
        gn_results=gn_results,
        build_zbi_tests=True,
        build_images=True,
        image_filter=lambda image: image['name'] == QEMU_KERNEL_NAME,
    )

  zbi_tests_by_task = {}
  requests = []
  for name, zbi_test in gn_results.zbi_tests.iteritems():
    task_name = '%s - QEMU' % name
    with api.step.nest('prepare test: %s' % task_name):
      requests.append(CreateQEMURequest(api, task_name, zbi_test, gn_results))
      zbi_tests_by_task[task_name] = zbi_test

  request_metadata = api.swarming.trigger(
      'trigger zbi tests',
      requests,
      cancel_extra_tasks=True)

  output_dir = api.path.mkdtemp('swarming')
  results = api.swarming.collect(
      'collect', tasks=request_metadata, output_dir=output_dir)

  # Analyze tests results.
  symbolize_tool = PrebuiltPath(api, api.path['start_dir'], 'tools',
                                'symbolize').join('symbolize')
  clang_dir = PrebuiltPath(api, api.path['start_dir'], 'third_party', 'clang')
  llvm_symbolizer = clang_dir.join('bin', 'llvm-symbolizer')
  build_id_dirs = (
      gn_results.zircon_build_dir.join('.build-id'),
      clang_dir.join('lib', 'debug', '.build-id'),
  )

  failures = []
  with api.step.defer_results():
    for result in results:
      zbi_test = zbi_tests_by_task[result.name]
      symbolizer_json_output = api.path['cleanup'].join(
          result.name, 'symbolizer-output.json')
      with api.step.nest(result.name) as result_step:
        api.testing.analyze_task_result(
            result=result,
            build_id_dirs=build_id_dirs,
            symbolize_tool=symbolize_tool,
            llvm_symbolizer=llvm_symbolizer,
            symbolizer_json_output=symbolizer_json_output,
        )

        # Because of the way these tests run (they are the only user-mode process in
        # the system, and then the system shuts down) we can't collect an exit code or
        # nicely structured output, so we have to search the output for a hard-coded
        # string to detect success.

        # TODO(mohrr) abstract this out because qemu and devices will differ.
        if zbi_test['success_string'] in result.output:
          result_step.presentation.status = api.step.SUCCESS
        else:
          failures.append(result.name)
          result_step.presentation.status = api.step.FAILURE

  if failures:
    raise api.step.StepFailure('ZBI test failures: ' + ','.join(failures))


def GenTests(api):

  def create_test(name, target, success=True):
    full_name = '%s-%s' % (name, target)
    test = api.test(full_name)
    test += api.buildbucket.ci_build(
        git_repo='https://fuchsia.googlesource.com/fuchsia')

    test += api.properties(
        project='zircon',
        manifest='manifest',
        remote='https://fuchsia.googlesource.com/fuchsia',
        target_cpu=target,
        variants=['clang'])

    zbi_test = api.build.mock_zbi_test(target)
    test += api.step_data('build.read zbi test manifest',
                          api.json.output([zbi_test]))

    task_name = '%s - QEMU' % zbi_test['name']

    # Step test data for triggering the booted tests task.
    test += api.step_data('trigger zbi tests',
                          api.swarming.trigger(task_names=[task_name]))

    if success:
      task_result = api.swarming.task_result(
          id='0', name=task_name, output=zbi_test['success_string'])
    else:
      # This task should trigger a failure because its output does not contain
      # the success string.
      task_result = api.swarming.task_result(
          id='0', name=task_name, output='not success')

    test += api.step_data('collect',
                          api.swarming.collect(task_results=[task_result]))

    return test

  yield create_test('zbi_test', target='arm64', success=True)
  yield create_test('zbi_test_failure', target='x64', success=False)
