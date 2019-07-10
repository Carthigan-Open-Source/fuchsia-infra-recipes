# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for testing Recipes."""

import os

from recipe_engine.recipe_api import Property

DEPS = [
    'infra/build_input_resolver',
    'infra/checkout',
    'infra/git',
    'infra/gitiles',
    'infra/spec',
    'recipe_engine/buildbucket',
    'recipe_engine/cipd',
    'recipe_engine/context',
    'recipe_engine/json',
    'recipe_engine/led',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/python',
    'recipe_engine/raw_io',
    'recipe_engine/step',
    'recipe_engine/swarming',
]

PROPERTIES = {
    'project':
        Property(kind=str, help='Jiri remote manifest project', default=None),
    'manifest':
        Property(kind=str, help='Jiri manifest to use'),
    'remote':
        Property(kind=str, help='Remote manifest repository'),
}


def RunSteps(api, project, manifest, remote):
  # Resolve the build input to always contain a Gitiles commit.
  bb_build = api.buildbucket.build
  api.build_input_resolver.resolve(bb_build.input)

  with api.context(infra_steps=True):
    api.checkout.with_options(
        path=api.path['start_dir'],
        manifest=manifest,
        remote=remote,
        project=project,
        build_input=bb_build.input,
    )

  # Run the recipe unit tests.
  recipes_path = api.path['start_dir'].join('infra', 'recipes')
  with api.context(cwd=recipes_path):
    api.python('test', api.context.cwd.join('recipes.py'), args=['test', 'run'])

  # Check out the current change.
  commit = bb_build.input.gitiles_commit
  url = 'https://{}/{}'.format(commit.host, commit.project)
  checkout_path = api.path['start_dir'].join('checkout')
  api.git.checkout(url=url, ref=commit.ref, path=checkout_path)

  # TODO(IN-1239) Don't use hardcoded builder list.
  builders = [
      'luci.fuchsia.try:fuchsia-x64-debug',
      'luci.fuchsia.try:fuchsia-arm64-debug',
  ]

  # Spawn and collect all child builds. Do so within the recipes repository
  # (required for the 'edit-recipe-bundle' step).
  with api.context(cwd=recipes_path):
    subbuild_ids = []
    for b in builders:
      res = (
          api.led('get-builder', b).then('edit-recipe-bundle').then('launch'))
      subbuild_ids.append(res.result['swarming']['task_id'])

  # TODO(IN-1239) Create build steps and use api.cq to collect results.
  # For now, faking the results of swarming.collect into looking like steps.
  # Can't use cq.record_triggered_build_ids because the swarming hash is not
  # a build id. Eventually should be able to create builds on the fly that
  # then launch swarming jobs.
  results = []
  if subbuild_ids:
    results = api.swarming.collect('collect', subbuild_ids)

  # Process results.
  failed = [task for task in results if not task.success]
  passed = [task for task in results if task.success]

  # Surface failures at the top of the list.
  for task in failed:
    step_result = api.step(task.name, None)
    step_result.presentation.status = api.step.FAILURE
  for task in passed:
    step_result = api.step(task.name, None)
    step_result.presentation.status = api.step.SUCCESS

  if failed:
    raise api.step.StepFailure('subbuild(s) failed: {}'.format(', '.join(
        step.name for step in failed)))


def GenTests(api):
  #yapf:disable
  def led_step_data(i, task_id, retcode=0):
    i_part = '' if i == 1 else ' ({})'.format(i)

    if task_id:
      launch_data = {
          'swarming': {
              'host_name': 'chromium-swarm.appspot.com',
              'task_id': task_id,
          }
      }
    else:
      launch_data = {}

    get_builder_data = api.step_data(
        'led get-builder' + i_part,
        stdout=api.json.output({'task_data': 'foo'}),
        retcode=retcode)

    launch_data = api.step_data(
        'led launch' + i_part,
        stdout=api.json.output(launch_data),
        retcode=retcode)

    if retcode:
      return get_builder_data
    return get_builder_data + launch_data

  yield (api.test('cq_try') +
         api.gitiles.refs('refs', ['refs/heads/master', 'c' * 40]) +
         led_step_data(1, 'deadbeef') +
         led_step_data(2, 'defaced') +
         api.buildbucket.try_build(
             git_repo='https://fuchsia.googlesource.com/infra/recipes') +
         api.properties.tryserver(
             manifest='manifest/minimal',
             remote='https://fuchsia.googlesource.com/infra/recipes',
         ))

  props = api.properties(
      project='garnet',
      manifest='manifest/garnet',
      remote='https://fuchsia.googlesource.com/garnet',
      import_in='manifest/third_party',
      import_from='zircon')

  ci_build = api.buildbucket.ci_build(
      project='infra/recipes',
      git_repo='https://fuchsia.googlesource.com/infra/recipes',
  )

  def task_result(id, failed=False):
    return api.swarming.task_result(
        id=id,
        name='task-{}'.format(id),
        state=api.swarming.TaskState.COMPLETED,
        failure=failed,
    )

  def collect_step_data(results):
    return api.override_step_data('collect', api.swarming.collect(results))

  # Simple case, should pass easily.
  yield (
    api.test('two_pass') +
    props +
    ci_build +
    led_step_data(1, 'deadbeef') +
    led_step_data(2, 'defaced') +
    collect_step_data([task_result(1), task_result(2)]))

  yield (
    api.test('one_pass_one_broken') +
    props +
    ci_build +
    led_step_data(1, 'deadbeef') +
    led_step_data(2, None, retcode=-1))

  yield (
    api.test('one_pass_one_fail') +
    props +
    ci_build +
    led_step_data(1, 'deadbeef') +
    led_step_data(2, 'defaced') +
    collect_step_data([task_result(1), task_result(2, failed=True)]))

  #yapf:enable
