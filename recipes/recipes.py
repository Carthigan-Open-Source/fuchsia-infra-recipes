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
    'recipe_engine/file',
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


def get_affected_recipes(api):
  """Collect affected recipes. For now assume we care about all recipes."""

  with api.step.nest('get_affected_recipes') as outer_step:
    recipes_path = api.path['start_dir'].join('infra').join('recipes')
    recipe_files = api.file.listdir(
        'ls-recipes',
        recipes_path.join('recipes'),
        test_data=['recipes.py', 'fuchsia.py', 'sdk.expected', 'foo'])
    recipes = []
    for recipe_file in recipe_files:
      name, ext = api.path.splitext(recipe_file)
      if ext == '.py':
        recipes.append(api.path.basename(name))

    # Note that this command looks at the differences present in the most
    # recent commit. It ignores any local changes.
    # TODO(IN-1239) do something intelligent if local changes are present
    with api.context(cwd=recipes_path):
      changed_files = api.git.get_changed_files(
          commit='HEAD', test_data=['recipes/fuchsia.py', 'recipes/foo'])

    res = api.step('recipes-analyze', [
        recipes_path.join('recipes.py'), 'analyze',
        api.json.input({
            'recipes': recipes,
            'files': changed_files
        }),
        api.json.output()
    ])

    outer_step.presentation.logs['affected recipes'] = res.json.output[
        'recipes']

    return res.json.output['recipes']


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

  # TODO(IN-1239) Don't use hardcoded builder list.
  builders = [
      'fuchsia.try/fuchsia-x64-debug',
      'fuchsia.try/fuchsia-arm64-debug',
  ]

  affected_recipes = get_affected_recipes(api)
  # TODO(IN-1239) Support more than fuchsia recipe.
  if 'fuchsia' not in affected_recipes:
    return

  # Spawn and collect all child builds. Do so within the recipes repository
  # (required for the 'edit-recipe-bundle' step).
  with api.context(cwd=recipes_path):
    subbuild_ids = []
    for b in builders:
      with api.step.nest(b.replace('.', '_')) as outer_step:
        testing_cl = 'https://fuchsia-review.googlesource.com/c/fuchsia/+/300448'

        led_name = 'luci.{}'.format(b.replace('/', ':'))
        res = (
            api.led('get-builder', led_name).then('edit-recipe-bundle').then(
                'edit-cr-cl', testing_cl).then('launch'))

        # Grabbing link from substep to show in unexpanded main step.  The led
        # module has very similar code, but getting to that link requires
        # expanding this step in the UI.
        # https://chromium.googlesource.com/infra/luci/recipes-py/+/c311cdcc/recipe_modules/led/api.py#83
        swarming = res.result['swarming']
        outer_step.presentation.links['Swarming task'] = (
            'https://%s/task?id=%s' %
            (swarming['host_name'], swarming['task_id']))

        subbuild_ids.append(swarming['task_id'])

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
  def led_step_data(name, task_id=0, retcode=0):
    get_builder_step_data = api.step_data(
        '{}.led get-builder'.format(name),
        stdout=api.json.output({'task_data': 'foo'}),
        retcode=retcode)

    launch_data = {
        'swarming': {
            'host_name': 'chromium-swarm.appspot.com',
            'task_id': task_id or 0,
        }
    }

    launch_step_data = api.step_data(
        '{}.led launch'.format(name),
        stdout=api.json.output(launch_data),
        retcode=retcode)

    if retcode:
      return get_builder_step_data
    return get_builder_step_data + launch_step_data

  def affected_recipes_data(recipes,
                            error=None,
                            invalid_recipes=(),
                            step_name='get_affected_recipes.recipes-analyze'):
    output = {
        'recipes': list(recipes),
        'error': error or '',
        'invalidRecipes': list(invalid_recipes),
    }
    retcode = -1 if error else 0
    return api.step_data(step_name, api.json.output(output), retcode=retcode)

  yield (api.test('cq_try') +
         api.gitiles.refs('refs', ['refs/heads/master', 'c' * 40]) +
         affected_recipes_data(['fuchsia']) +
         led_step_data('fuchsia_try/fuchsia-x64-debug', 'deadbeef') +
         led_step_data('fuchsia_try/fuchsia-arm64-debug', 'defaced') +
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
    affected_recipes_data(['fuchsia']) +
    led_step_data('fuchsia_try/fuchsia-x64-debug', 'deadbeef') +
    led_step_data('fuchsia_try/fuchsia-arm64-debug', 'defaced') +
    collect_step_data([task_result(1), task_result(2)]))

  yield (
    api.test('one_pass_one_broken') +
    props +
    ci_build +
    affected_recipes_data(['fuchsia']) +
    led_step_data('fuchsia_try/fuchsia-x64-debug', 'deadbeef') +
    led_step_data('fuchsia_try/fuchsia-arm64-debug', None, retcode=-1))

  yield (
    api.test('one_pass_one_fail') +
    props +
    ci_build +
    affected_recipes_data(['fuchsia']) +
    led_step_data('fuchsia_try/fuchsia-x64-debug', 'deadbeef') +
    led_step_data('fuchsia_try/fuchsia-arm64-debug', 'defaced') +
    collect_step_data([task_result(1), task_result(2, failed=True)]))

  yield (
      api.test('fuchsia_recipe_unaffected') +
      props +
      ci_build +
      affected_recipes_data(['qemu']))

  #yapf:enable
