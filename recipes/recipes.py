# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for testing Recipes."""

import collections
import os
import re

import attr
from recipe_engine.recipe_api import Property

DEPS = [
    'infra/build_input_resolver',
    'infra/checkout',
    'infra/commit_queue',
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

  with api.step.nest('get_affected_recipes') as parent_step:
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

    affected_recipes = [x for x in res.json.output['recipes'] if x != 'recipes']
    parent_step.presentation.logs['affected recipes'] = affected_recipes

    return affected_recipes


def norm_builder_name(name):
  name = name.replace('luci.', '')
  name = re.split(r'[/:]', name)
  return '{}:{}'.format('.'.join(name[:-1]), name[-1])


@attr.s
class Build(object):
  name = attr.ib()
  data = attr.ib()
  recipes = attr.ib()
  swarming_host = attr.ib(default=None)
  swarming_id = attr.ib(default=None)

  @property
  def swarming_link(self):
    return 'https://{}/task?id={}'.format(self.swarming_host, self.swarming_id)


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

  builders = [norm_builder_name(x) for x in api.commit_queue.all_tryjobs()]
  step = api.step('normalized_tryjobs', None)
  step.presentation.logs['tryjobs'] = sorted(builders)

  affected_recipes = get_affected_recipes(api)

  builds = {}
  with api.step.nest('get and check builders against affected recipes') as nest:
    with api.context(cwd=recipes_path):
      subbuild_ids = []
      for b in builders:
        with api.step.nest(b) as parent_step:
          builder_data = api.led('get-builder', 'luci.{}'.format(b))
          recipes = set()
          for slice_ in builder_data.result['job_slices']:
            recipes.add(slice_['userland']['recipe_properties']['recipe'])

          parent_step.presentation.logs['recipes_used'] = recipes

          if recipes.intersection(affected_recipes):
            builds[b] = Build(name=b, data=builder_data, recipes=recipes)
            parent_step.step_summary_text = 'SELECTED'
          else:
            parent_step.step_summary_text = 'skipped'
    nest.step_summary_text = 'SELECTED {} BUILDS'.format(len(builds))

  # Spawn and collect all child builds. Do so within the recipes repository
  # (required for the 'edit-recipe-bundle' step).
  with api.step.nest('configure and launch builds') as nest:
    with api.context(cwd=recipes_path):
      for build in builds.itervalues():
        with api.step.nest(build.name) as parent_step:
          testing_cl = 'https://fuchsia-review.googlesource.com/c/fuchsia/+/300448'
          build.data.result['top_level']['name'] = build.name
          res = build.data.then('edit-recipe-bundle').then(
              'edit-cr-cl', testing_cl).then('launch')

          # Grabbing link from substep to show in unexpanded main step.  The led
          # module has very similar code, but getting to that link requires
          # expanding this step in the UI.
          # https://chromium.googlesource.com/infra/luci/recipes-py/+/c311cdcc/recipe_modules/led/api.py#83
          build.swarming_host = res.result['swarming']['host_name']
          build.swarming_id = res.result['swarming']['task_id']

          parent_step.presentation.links['Swarming task'] = build.swarming_link

    nest.presentation.step_summary_text = 'LAUNCHED {} BUILDS'.format(
        len(builds))

  # TODO(IN-1239) Create build steps and use api.cq to collect results.
  # For now, faking the results of swarming.collect into looking like steps.
  # Can't use cq.record_triggered_build_ids because the swarming hash is not
  # a build id. Eventually should be able to create builds on the fly that
  # then launch swarming jobs.
  results = []
  if builds:
    results = api.swarming.collect('collect',
                                   [x.swarming_id for x in builds.itervalues()])

  # Process results.
  failed = [task for task in results if not task.success]
  passed = [task for task in results if task.success]

  def create_result_step(task, passed):
    step = api.step(task.name, None)
    step.presentation.links['Swarming task'] = builds[task.name].swarming_link
    step.presentation.status = api.step.SUCCESS if passed else api.step.FAILURE

  with api.step.nest('passed builds') as nest:
    for task in passed:
      create_result_step(task, passed=True)
    nest.presentation.step_summary_text = '{} PASSES'.format(len(passed))

  with api.step.nest('failed builds') as nest:
    for task in failed:
      create_result_step(task, passed=False)
    nest.presentation.step_summary_text = '{} FAILURES'.format(len(failed))

  if failed:
    raise api.step.StepFailure('subbuild(s) failed: {}'.format(', '.join(
        step.name for step in failed)))


def GenTests(api):
  #yapf:disable
  def led_step_data(name, recipe, task_id=0, skip=False):
    builder_data = {
        'top_level': {
            'name': 'led: bb-1-{}'.format(name),
        },
        'job_slices': [
            {
                'userland': {
                    'recipe_properties': {
                        'recipe': recipe,
                    },
                },
            },
        ],
    }

    result = api.step_data(
        'get and check builders against affected recipes.{}.'
        'led get-builder'.format(name),
        stdout=api.json.output(builder_data))

    if skip:
      return result

    launch_data = {
        'swarming': {
            'host_name': 'chromium-swarm.appspot.com',
            'task_id': task_id or 0,
        }
    }

    result += api.step_data(
        'configure and launch builds.{}.led launch'.format(name),
        stdout=api.json.output(launch_data))

    return result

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
         api.commit_queue.test_data() +
         affected_recipes_data(['none']) +
         led_step_data('fuchsia.try:fuchsia-x64-debug',
                       'fuchsia',
                       skip=True) +
         led_step_data('fuchsia.try:fuchsia-arm64-debug',
                       'fuchsia',
                       skip=True) +
         led_step_data('fuchsia.try:cobalt-x64-linux',
                       'cobalt',
                       skip=True) +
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

  def task_result(name, failed=False):
    return api.swarming.task_result(
        id=len(name),
        name=name,
        state=api.swarming.TaskState.COMPLETED,
        failure=failed,
    )

  def collect_step_data(results):
    return api.override_step_data('collect', api.swarming.collect(results))

  yield (
    api.test('two_pass_one_skip') +
    props +
    ci_build +
    api.commit_queue.test_data() +
    affected_recipes_data(['fuchsia']) +
    led_step_data('fuchsia.try:cobalt-x64-linux',
                  'cobalt',
                  skip=True) +
    led_step_data('fuchsia.try:fuchsia-x64-debug',
                  'fuchsia',
                  task_id='deadbeef') +
    led_step_data('fuchsia.try:fuchsia-arm64-debug',
                  'fuchsia',
                  task_id='defaced') +
    collect_step_data([task_result('fuchsia.try:fuchsia-x64-debug'),
                       task_result('fuchsia.try:fuchsia-arm64-debug')]))

  yield (
    api.test('one_pass_one_fail_one_skip') +
    props +
    ci_build +
    api.commit_queue.test_data() +
    affected_recipes_data(['fuchsia']) +
    led_step_data('fuchsia.try:cobalt-x64-linux',
                  'cobalt',
                  skip=True) +
    led_step_data('fuchsia.try:fuchsia-x64-debug',
                  'fuchsia',
                  task_id='deadbeef') +
    led_step_data('fuchsia.try:fuchsia-arm64-debug',
                  'fuchsia',
                  task_id='defaced') +
    collect_step_data([task_result('fuchsia.try:fuchsia-x64-debug'),
                       task_result('fuchsia.try:fuchsia-arm64-debug', failed=True)]))

  yield (
      api.test('fuchsia_recipe_unaffected') +
      props +
      ci_build +
      api.commit_queue.test_data() +
      affected_recipes_data(['qemu']) +
      led_step_data('fuchsia.try:cobalt-x64-linux',
                    'cobalt',
                    skip=True) +
      led_step_data('fuchsia.try:fuchsia-x64-debug',
                    'fuchsia',
                    skip=True) +
      led_step_data('fuchsia.try:fuchsia-arm64-debug',
                    'fuchsia',
                    skip=True))

  #yapf:enable
