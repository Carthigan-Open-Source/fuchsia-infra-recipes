# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_test_api


class FuchsiaTestApi(recipe_test_api.RecipeTestApi):

  def test(self,
           name,
           clear_default_properties=False,
           clear_default_steps=False,
           tryjob=False,
           expect_failure=False,
           properties={},
           steps=()):  # pragma: no cover
    """Returns a test case appropriate for yielding from GenTests().

    Provides default property values for the common cases.

    Args:
      name: Test name.
      clear_default_properties: If true, does not provide default values.
          However, setting tryjob=True does still add the tryjob-related
          properties. Buildbucket properties are always added.
      clear_default_steps: If true, does not automatically add steps
          based on the input properties.
      tryjob: If true, adds tryjob-related properties.
      expect_failure: If true, the test is expected to fail before
          completion, so certain common steps shouldn't be expected to happen.
      properties: A required dict of properties to override for this test.
      steps: An optional sequence of RecipeTestApi.step_data objects to append to
          the output of this function.

    Returns:
      TestData object.
    """
    # Tests shouldn't try to create their own tryjob environment, in the same way
    # that cr-buildbucket builders shouldn't specify tryjob-related properties.
    if 'tryjob' in properties:
      raise ValueError('Test "%s": Do not specify a "tryjob" property; '
                       'use the tryjob arg.' % name)  # pragma: no cover

    project = properties.get('project', 'garnet')

    if clear_default_properties:
      final_properties = {}
    else:
      final_properties = dict(
          manifest='manifest/minimal',
          remote='https://fuchsia.googlesource.com/integration',
          repo='fuchsia',
          project='integration',
          target='x64',
          packages=['%s/packages/default' % project],
          gcs_bucket='###fuchsia-build###',
      )
    if 'buildbucket' in properties:
      # Re-evaluate this restriction if a test really needs to specify its
      # own buildbucket properties.
      raise ValueError(
          'Test "%s": Do not specify a "buildbucket" property; '
          'the test API should provide it.' % name)  # pragma: no cover

    if tryjob:
      final_properties.update(
          dict(
              # TODO(joshuaseaton): Figure out why removing this results in
              # `project` not being supplied to the recipe in certain test
              # cases.
              gerrit_project=project,
              tryjob=True,
          ))

    # Provided properties override the defaults.
    final_properties.update(properties)

    # Add implicit steps.
    extra_steps = []
    if not clear_default_steps:
      # Don't add these if the test is expected to raise an exception;
      # the recipes engine will complain that these steps aren't consumed.
      get_bool = lambda flag, name: \
      final_properties.get(name, final_properties.get(flag+'.'+name, False))
      run_tests = get_bool('build', 'run_tests')
      run_host_tests = get_bool('test', 'run_host_tests')
      requires_secrets = get_bool('test','requires_secrets')
      on_device = final_properties.get('device_type', 'QEMU') != 'QEMU'
      on_device = on_device or final_properties.get('test.device_type', 'QEMU') != 'QEMU'

      if requires_secrets:
        extra_steps.extend(self.secrets_step_data())
      if run_tests and not expect_failure:
        outputs = ['out.tar'] if on_device else ['output.fs']
        extra_steps.append(self.tasks_step_data(
          self.m.swarming.task_result(id='1', name='test', outputs=outputs)))
        extra_steps.append(self.test_step_data())
      if run_host_tests and not expect_failure:
        extra_steps.append(self.test_step_data(host_results=True))

    # Assemble the return value.
    ret = super(FuchsiaTestApi, self).test(name)

    if tryjob:
      ret += self.m.properties.tryserver(**final_properties)
    else:
      ret += self.m.properties(**final_properties)

    # Add buildbucket properties
    git_repo = "https://fuchsia.googlesource.com/" + project
    if tryjob:
      ret += self.m.buildbucket.try_build(project=project, git_repo=git_repo)
    else:
      ret += self.m.buildbucket.ci_build(project=project, git_repo=git_repo)

    for s in extra_steps:
      ret += s
    for s in steps:
      # Provided steps override implicit steps.
      ret += s
    return ret

  def tasks_step_data(self, *task_results):
    """Returns mock step data for collecting Swarming test tasks.

    This should be used by any test which calls api.fuchsia.test*().

    Args:
      task_results (seq[StepTestData]): step test data to be used for the
        collect step.

    Returns:
      RecipeTestApi.step_data for the collect step.
    """
    return self.step_data('collect', self.m.swarming.collect(task_results))

  def shards_step_data(self, shards, load_back=True):
    """Returns mock step data for test shards.

    This should be used by any test which calls api.fuchsia.test*() and expects
    to shard tests.

    Args:
      shards (seq[api.testsharder.Shard]): A set of example shards which should
        be used as step data for the result of invoking the testsharder.

    Returns:
      RecipeTestApi.step_data for the extract_results step.
    """
    # The step 'downloading build artifacts.load test shards from json' is to moke
    # shard data for isolate download shards. After this fuchsia.test_api split to build.test_api
    # and testing.test_api, each of them will have their own shards_step_data() to return the
    # shards step data with their specific step_name.
    if load_back:
      return self.m.testsharder.execute(
               step_name='create test shards', shards=shards) +\
             self.m.testsharder.execute(
                step_name='download build artifacts.load test shards', shards=shards)
    else:
      return self.m.testsharder.execute(step_name='create test shards', shards=shards)

  def test_step_data(self, failure=False, host_results=False, shard_name=''):
    """Returns mock step data for test results.

    This should be used by any test which calls api.fuchsia.test*() and expects
    it to make it to the tests analysis phase.

    Args:
      failure (bool): Whether a test failed or not.
      host_results (bool): Whether mock step data is being return for host tests

    Returns:
      RecipeTestApi.step_data for the extract_results step.
    """
    result = 'FAIL' if failure else 'PASS'

    # Host Results locally and do not require an 'extract results' step.
    if host_results:
      step_name = 'run host tests'
    else:
      if shard_name:
        step_name = '%s test results.extract' % shard_name
      else:
        step_name = 'extract results'

    test_name_prefix = '[START_DIR]' if host_results else ''
    summary_json = self.m.json.dumps({
        'tests': [{
            'name': '%s/hello' % test_name_prefix,
            'output_file': 'hello.out',
            'result': result
        },
                  {
                      'name': 'benchmark.catapult_json',
                      'output_file': 'benchmark.catapult_json',
                      'result': result
                  }],
        'outputs': {
            'goodbye-txt': 'goodbye.txt'
        }
    })
    return self.step_data(
        step_name,
        self.m.raw_io.output_dir({
            'summary.json': summary_json,
            'hello.out': 'hello',
            'goodbye.txt': 'goodbye',
            'benchmark.catapult_json': '["dummy_catapult_data"]',
        }))
  def mock_image_data(self):
    return self.m.json.output({
      'zircon-a': {
        'path':'fuchsia.zbi',
        'type': 'zbi',
        'name': 'zircon-a',
        'bootserver_pave': ['--boot', '--zircona']
      },
      'netboot': {
        'path': 'netboot.zbi',
        'bootserver_netboot': ['--boot'],
        'type': 'zbi',
        'name': 'netboot'
      }
    })

  def secrets_step_data(self):
    """Returns mock step data for the secrets pipeline.

    This should be used by any test which calls api.fuchsia.test() with
    requires_secrets is set to True.

    Returns:
      list(RecipeTestApi.step_data) for the steps around secrets decryption.
    """
    step_data = []
    secret_name = 'auth-token'
    step_data.append(
        self.step_data(
            'process secret specs.list',
            self.m.file.listdir([
                '%s.json' % secret_name,
                'ciphertext'  # the 'ciphertext' subdir, which will be skipped.
            ])))
    step_data.append(
        self.step_data('process secret specs.read spec for %s' % secret_name,
                       self.m.json.output({
                           'cloudkms_key_path': 'key-path',
                       })))
    step_data.append(
        self.step_data(
            'process secret specs.decrypt secret for %s' % secret_name,
            self.m.raw_io.output_text('plaintext')))
    return step_data
