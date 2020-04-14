# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for running zbi tests."""

import copy

from recipe_engine.config import Enum, List
from recipe_engine.post_process import StatusSuccess, StatusFailure
from recipe_engine.recipe_api import Property

from RECIPE_MODULES.fuchsia.swarming_retry import api as swarming_retry_api

DEPS = [
    'fuchsia/build',
    'fuchsia/checkout',
    'fuchsia/emu',
    'fuchsia/status_check',
    'fuchsia/swarming_retry',
    'fuchsia/symbolize',
    'fuchsia/testing',
    'fuchsia/testing_requests',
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

BOTANIST_DEVICE_CONFIG = '/etc/botanist/config.json'
CATALYST_DEVICE_CONFIG = '/etc/catalyst/config.json'
IMAGES_JSON = 'images.json'
QEMU_KERNEL_NAME = 'qemu-kernel'

# The log level to use for botanist invocations in test tasks. Can be one of
# "fatal", "error", "warning", "info", "debug", or "trace", where "trace" is
# the most verbose, and fatal is the least.
BOTANIST_LOG_LEVEL = 'debug'

# The version of catalyst to use.
CATALYST_CIPD_REVISION = 'git_revision:51c3efb46b83a76540ffda4f181eb7c2548aa9ec'

PROPERTIES = {
    'manifest':
        Property(kind=str, help='Jiri manifest to use'),
    'remote':
        Property(kind=str, help='Remote manifest repository'),
    'target_cpu':
        Property(kind=Enum(*TARGETS), help='Target to build'),
    'variants':
        Property(kind=List(basestring), help='Variants to use'),
    'allowed_device_types':
        Property(kind=List(basestring), help='Allowed device types to run on'),
}


def prebuilt_path(api, checkout_root, *path):
  """Returns the Path to the host-platform subdir under the given subdirs."""
  path = list(path)
  path.append('{os}-{arch}'.format(
      os=api.platform.name,
      arch={'intel': 'x64'}[api.platform.arch],
  ))
  return checkout_root.join('prebuilt', *path)


class Task(swarming_retry_api.TriggeredTask):

  def __init__(self, api, name, zbi_test, qemu_kernel, checkout_root,
               gn_results, target_cpu, device_type, build_type, product,
               variants, **kwargs):
    super(Task, self).__init__(api=api, name=name, request=None, **kwargs)
    self._checkout_root = checkout_root
    self._gn_results = gn_results
    self._target_cpu = target_cpu
    self._zbi_test = copy.deepcopy(zbi_test)
    self._qemu_kernel = qemu_kernel
    self._device_type = device_type
    self._build_type = build_type
    self._product = product
    self._variants = variants

    if api.emu.is_emulator_type(device_type):
      self._create_emu_request()
    else:
      self._create_device_request()

  def _create_emu_request(self):
    isolate_tree = self._api.file.symlink_tree(
        root=self._api.path.mkdtemp('isolate'))

    # The follow images might be coming from zircon build and thus be given at
    # relative paths that leave the fuchsia build directory. This will not make
    # sense when we translate these paths over to the test task, so we link
    # these entries into the root of isolate tree to ensure that these paths
    # remain sensible in any case.
    for img in [self._zbi_test, self._qemu_kernel]:
      new_path = self._api.path.basename(img['path'])
      isolate_tree.register_link(
          target=self._gn_results.fuchsia_build_dir.join(img['path']),
          linkname=isolate_tree.root.join(new_path))
      img['path'] = new_path

    isolate_tree.register_link(
        target=self._gn_results.tool('botanist', self._target_cpu),
        linkname=isolate_tree.root.join('botanist'),
    )
    isolate_tree.create_links('create tree of images')

    # TODO(IN-1420) botanist expects test to be named 'zircon-a'
    self._zbi_test['name'] = 'zircon-a'
    # botanist uses 'type' + 'name' to identify images. 'type' cannot be empty
    self._zbi_test['type'] = 'zbi'

    image_manifest_path = isolate_tree.root.join(IMAGES_JSON)
    image_manifest = [self._zbi_test, self._qemu_kernel]
    self._api.file.write_json(
        'write image manifest', image_manifest_path, image_manifest, indent=2)

    isolated = self._api.isolated.isolated(isolate_tree.root)
    isolated.add_dir(isolate_tree.root)
    isolated_hash = isolated.archive('isolate images')

    ensure_file = self._api.cipd.EnsureFile()

    if self._device_type == 'QEMU':
      self._api.emu.add_qemu_to_ensure_file(ensure_file, subdir='qemu')

    dimensions = {
        'pool': 'fuchsia.tests',
        'os': 'Debian',
        'cpu': self._zbi_test['cpu'],
        'kvm': '1',
    }

    cmd = [
        './botanist',
        '-level', BOTANIST_LOG_LEVEL,
        'qemu',
        '-type', '%s' % self._device_type.lower(),
        '-qemu-dir', './%s/bin' % self._device_type.lower(),
        '-images', IMAGES_JSON,
        '-arch', self._zbi_test['cpu'],
        '-use-kvm',
    ]  # yapf: disable

    env_name = '%s-%s' % (self._device_type, self._zbi_test['cpu'])
    tags = {
        'board': self._target_cpu,
        'build_type': self._build_type,
        'product': self._product,
        'task_name': self.name,
        'test_environment_name': env_name,
        'variants': self._variants,
    }
    request = self._api.swarming.task_request().with_name(self.name).with_tags(
        self._api.testing_requests.create_swarming_tags(tags))
    timeout = self._zbi_test.get('timeout', TEST_EXECUTION_TIMEOUT_SECS)
    self._request = request.with_slice(0, request[0]
        .with_command(cmd)
        .with_isolated(isolated_hash)
        .with_dimensions(**dimensions)
        .with_execution_timeout_secs(timeout)
        .with_expiration_secs(TEST_EXPIRATION_TIMEOUT_SECS)
        .with_io_timeout_secs(TEST_IO_TIMEOUT_SECS)
        .with_cipd_ensure_file(ensure_file)
    )  # yapf: disable

  def _create_device_request(self):
    isolate_tree = self._api.file.symlink_tree(
        root=self._api.path.mkdtemp('isolate'))
    isolate_tree.register_link(
        target=self._gn_results.fuchsia_build_dir.join(self._zbi_test['path']),
        linkname=isolate_tree.root.join(
            self._api.path.basename(self._zbi_test['path'])))
    # We isolate the ZBI to the root of the directory to be isolated.
    self._zbi_test['path'] = self._api.path.basename(self._zbi_test['path'])

    for tool in ('botanist', 'seriallistener', 'bootserver_new'):
      isolate_tree.register_link(
          target=self._gn_results.tool(tool, 'x64'),
          linkname=isolate_tree.root.join(tool),
      )

    image_manifest_path = isolate_tree.root.join(IMAGES_JSON)
    image_manifest = [self._zbi_test]
    self._api.file.write_json(
        'write image manifest', image_manifest_path, image_manifest, indent=2)

    ensure_file = self._api.cipd.EnsureFile()

    config = BOTANIST_DEVICE_CONFIG
    dimensions = {
        'pool': 'fuchsia.tests',
        'device_type': self._device_type,
        'serial': '1',
    }

    # Construct the botanist command
    cmd = [
        './botanist',
        '-level', BOTANIST_LOG_LEVEL,
        'run',
        '-images', IMAGES_JSON,
        '-serial-log', self._api.testing_requests.SERIAL_LOG_NAME,
        '-config', config,
        '-netboot',
        './seriallistener',
        '-timeout', '5m',
        '-stdout',
        '-success-str', self._zbi_test['success_string'],
    ] # yapf: disable

    isolate_tree.create_links('create tree of images')
    isolated = self._api.isolated.isolated(isolate_tree.root)
    isolated.add_dir(isolate_tree.root)
    isolated_hash = isolated.archive('isolate images')

    outputs = [self._api.testing_requests.SERIAL_LOG_NAME]
    env_name = '%s-%s' % (self._device_type, self._zbi_test['cpu'])
    tags = {
        'board': self._target_cpu,
        'build_type': self._build_type,
        'product': self._product,
        'task_name': self.name,
        'test_environment_name': env_name,
        'variants': self._variants,
    }
    timeout = self._zbi_test.get('timeout', TEST_EXECUTION_TIMEOUT_SECS)
    request = self._api.swarming.task_request().with_name(self.name).with_tags(
        self._api.testing_requests.create_swarming_tags(tags))
    self._request = request.with_slice(0, request[0].
        with_command(cmd).
        with_isolated(isolated_hash).
        with_dimensions(**dimensions).
        with_execution_timeout_secs(timeout).
        with_expiration_secs(TEST_EXPIRATION_TIMEOUT_SECS).
        with_io_timeout_secs(TEST_IO_TIMEOUT_SECS).
        with_cipd_ensure_file(ensure_file).
        with_outputs(outputs)
    )  # yapf: disable

  def process_result(self):
    attempt = self.attempts[-1]
    assert attempt.result
    result = attempt.result

    symbolize_tool = self._gn_results.tool('symbolize')
    clang_dir = prebuilt_path(self._api, self._checkout_root, 'third_party',
                              'clang')
    llvm_symbolizer = self._gn_results.tool('llvm-symbolizer')
    build_id_dirs = (
        self._gn_results.zircon_build_dir.join('.build-id'),
        clang_dir.join('lib', 'debug', '.build-id'),
    )

    with self._api.step.nest(result.name):
      attempt.logs['symbolized log'] = self._api.symbolize(
          symbolize_tool=symbolize_tool,
          build_id_dirs=build_id_dirs,
          llvm_symbolizer=llvm_symbolizer,
          data=result.output)

      # A kernel panic may be present in the logs even if the task timed
      # out, so check for that first.
      special_failure = self._api.testing.match_special_failure(
          result.output, test_output=True)
      if special_failure is not None:
        attempt.failure_reason = special_failure

      # Because of the way these tests run (they are the only user-mode
      # process in the system, and then the system shuts down) we can't
      # collect an exit code or nicely structured output, so we have to
      # search the output for a hard-coded string to detect success.
      is_emu_type = self._api.emu.is_emulator_type(self._device_type)
      if is_emu_type and self._zbi_test['success_string'] not in result.output:
        attempt.failure_reason = 'failed to find success string'

  def present_attempt(self, task_step, attempt, **kwargs):
    del task_step, kwargs  # Unused.
    name = '%s (%s)' % (attempt.name, 'pass' if attempt.success else 'fail')
    step = self._api.step(name, None)
    step.presentation.step_summary_text = attempt.failure_reason
    step.presentation.links['task UI'] = attempt.task_ui_link

    for log, data in attempt.logs.iteritems():
      step.presentation.logs[log] = data


def get_qemu_kernel(api, zbi_test, gn_results):
  is_eligible_img = lambda img: img['name'] == QEMU_KERNEL_NAME
  # A ZBI test may specify a `qemu_kernel_label` to point to an override of
  # the standard QEMU kernel.
  if 'qemu_kernel_label' in zbi_test:
    is_eligible_img = lambda img: img.get('label') == zbi_test[
        'qemu_kernel_label']
  options = list(filter(is_eligible_img, gn_results.image_manifest))
  if len(options) != 1:  # pragma: no cover
    raise api.step.StepFailure(
        'no QEMU kernel match found for %s. If \'qemu_kernel_label\' is \
          specified precisely one image with that label must exist; else, \
          precisely one with the name of %s must exist' %
        (zbi_test['name'], QEMU_KERNEL_NAME))
  qemu_kernel = copy.deepcopy(options[0])
  # We override  the metadata as botanist explicitly looks for an
  # image of name |QEMU_KERNEL_NAME| and type |kernel| to start a QEMU instance.
  qemu_kernel['name'] = QEMU_KERNEL_NAME
  qemu_kernel['type'] = 'kernel'
  return qemu_kernel


def RunSteps(api, manifest, remote, target_cpu, variants, allowed_device_types):
  """Builds and executes Zircon tests in QEMU on a different machine."""

  with api.context(infra_steps=True):
    assert manifest
    assert remote
    checkout = api.checkout.fuchsia_with_options(
        path=api.path['start_dir'].join('fuchsia'),
        build=api.buildbucket.build,
        manifest=manifest,
        remote=remote,
    )

  build_type = 'debug'
  product = 'products/bringup.gni'
  with api.step.nest('build'):
    gn_results = api.build.gen(
        checkout_root=checkout.root_dir,
        fuchsia_build_dir=checkout.root_dir.join('out', 'default'),
        target=target_cpu,
        build_type=build_type,
        product=product,
        variants=variants,
        # This forces GN to enter //garnet/tests/zircon/BUILD.gn, which
        # is necessary in order to generate the zbi test build API.
        # //bundles:infratools is necessary to build botanist.
        packages=['//garnet/tests/zircon:zbi_tests', '//bundles:infratools'],
    )

    # ZBI tests may specify another image to be run as the QEMU kernel.
    # Ensure that it is built.
    ninja_targets = set(['bundles:infratools'])
    path_targets = set()
    qemu_kernels = {}
    for name, zbi_test in gn_results.zbi_tests.iteritems():
      device_types = zbi_test.get('device_types', ['QEMU'])
      qemu_kernel = None
      if any(
          api.emu.is_emulator_type(device_type)
          for device_type in device_types):
        qemu_kernel = get_qemu_kernel(api, zbi_test, gn_results)
        path_targets.add(qemu_kernel['path'])
      qemu_kernels[name] = qemu_kernel

    # Remove duplicate QEMU kernel specifications.
    api.build.ninja(
        gn_results=gn_results,
        targets=ninja_targets,
        path_targets=path_targets,
        build_zbi_tests=True,
    )

  tasks = []
  for name, zbi_test in gn_results.zbi_tests.iteritems():
    if zbi_test.get('disabled', False):
      continue  # pragma: no cover
    allowed = set(allowed_device_types)
    specified = set(zbi_test.get('device_types', ['QEMU']))
    device_types = allowed.intersection(specified)

    for device_type in device_types:
      task_name = '%s - %s' % (name, device_type)
      with api.step.nest('prepare test: %s' % task_name):
        tasks.append(
            Task(
                api,
                name=task_name,
                zbi_test=zbi_test,
                # Copy, as the same qemu_kernel object might be shared between
                # two emulator device types, and both task requests might need
                # to modify the object.
                qemu_kernel=copy.deepcopy(qemu_kernels[name]),
                checkout_root=checkout.root_dir,
                gn_results=gn_results,
                target_cpu=target_cpu,
                device_type=device_type,
                build_type=build_type,
                product=product,
                variants=variants,
            ))

  with api.swarming_retry.retry(tasks) as retry:
    retry.run_tasks(collect_output_dir=api.path.mkdtemp('swarming'))
    retry.present_tasks()
    retry.raise_failures()


def GenTests(api):

  def test(name, zbi_test, status, output):
    device_types = zbi_test.get('device_types', ['QEMU'])

    test = api.status_check.test(name, status=status)
    test += api.buildbucket.ci_build(
        git_repo='https://fuchsia.googlesource.com/fuchsia')

    test += api.properties(
        manifest='manifest',
        remote='https://fuchsia.googlesource.com/fuchsia',
        target_cpu=zbi_test['cpu'],
        variants=['clang'],
        allowed_device_types=device_types,
    )

    test += api.step_data('build.read zbi test manifest',
                          api.json.output([zbi_test]))

    def get_task_data(task_name, device_type, task_id, output):
      if device_type not in ['QEMU', 'AEMU'
                            ] and zbi_test['success_string'] not in output:
        return api.swarming_retry.failed_task(
            task_name, task_id=task_id, output=output)
      return api.swarming_retry.passed_task(
          task_name, task_id=task_id, output=output)

    task_id = 123
    task_data = []
    task_retry_data = []
    failed_first_attempt = len(output) > 1
    for device in device_types:
      task_name = '%s - %s' % (zbi_test['name'], device)
      test += api.swarming_retry.trigger_data(
          name=task_name, task_id=task_id, iteration=0)
      task_data.append(
          get_task_data(task_name, device, task_id=task_id, output=output[0]))
      if failed_first_attempt:
        task_id += 1
        test += api.swarming_retry.trigger_data(
            name=task_name, task_id=task_id, iteration=1)
        task_retry_data.append(
            get_task_data(task_name, device, task_id=task_id, output=output[1]))
      task_id += 1

    test += api.swarming_retry.collect_data(task_data, iteration=0)
    if failed_first_attempt:
      test += api.swarming_retry.collect_data(task_retry_data, iteration=1)
    return test

  for cpu in ['arm64', 'x64']:
    zbi_test = api.build.mock_zbi_test(cpu, zircon=True)
    success_string = zbi_test['success_string']
    yield (
        test(cpu + '-pass', zbi_test, 'success', [success_string]) +
        api.post_process(StatusSuccess)
    )  # yapf: disable

    yield (
        test(cpu + '-fail', zbi_test, 'failure', ['not success', 'not success']) +
        api.post_process(StatusFailure)
    )  # yapf: disable

    yield (
        test(cpu + '-flake', zbi_test, 'success', ['not success', success_string]) +
        api.post_process(StatusSuccess)
    )  # yapf: disable

    # Including success string and "ZIRCON KERNEL PANIC" in output to clarify
    # that this fails because of the kernel panic and not because the
    # success string is not present.
    output = zbi_test['success_string'] + 'ZIRCON KERNEL PANIC'
    yield (
        test(cpu + '-kernel_panic', zbi_test, 'failure', [output, output]) +
        api.post_process(StatusFailure)
    )  # yapf: disable

  for cpu in ['arm64', 'x64']:
    for zircon in [True, False]:
      zbi_test = api.build.mock_zbi_test(cpu, override=True, zircon=zircon)
      success_string = zbi_test['success_string']
      name = ('zircon-' if zircon else 'fuchsia-') + cpu + '-override'
      yield (
          test(name, zbi_test, 'success', [success_string]) +
          api.post_process(StatusSuccess)
      )  # yapf: disable
