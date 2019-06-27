# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for testing Recipes."""

import os

from recipe_engine.recipe_api import Property

from PB.infra import presubmit as pb
from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2

# TODO(IN-1102): Temporary measure to make migrating to specs easier.
DEFAULT_SPEC_DIR = 'infra/config/generated'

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
    'spec_remote':
        Property(
            kind=str,
            help='URL of the specs git repository',
            default='http://fuchsia.googlesource.com/integration'),
}


def get_affected_recipes(api):
  """Collect affected recipes. For now assume we care about all recipes."""

  with api.step.nest('get_affected_recipes'):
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
    changed_files = api.git.get_changed_files(
        commit='HEAD', test_data=['recipes/fuchsia.py', 'recipes/foo'])

    test_output = {'invalidRecipes': [], 'recipes': ['fuchsia'], 'error': ''}

    res = api.step(
        'recipes-analyze', [
            recipes_path.join('recipes.py'), 'analyze',
            api.json.input({
                'recipes': recipes,
                'files': changed_files
            }),
            api.json.output()
        ],
        step_test_data=lambda: api.json.test_api.output(test_output))

    return res.json.output['recipes']


def RunSteps(api, project, manifest, remote, spec_remote):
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

  # Load the spec file.
  with api.step.nest('load spec') as bootstrap_step:
    bootstrap_step.presentation.step_text = 'loading spec'
    spec = api.spec.load_from_build(
        build=bb_build,
        spec_remote=spec_remote,
        spec_dir=DEFAULT_SPEC_DIR,
        Type=pb.Presubmit,
    )

  assert spec.triggers, 'triggers is undefined'
  assert spec.triggers.builders or spec.triggers.tryjobs_for_project, 'need at least one builder to trigger'

  # Check out the current change.
  commit = bb_build.input.gitiles_commit
  url = 'https://{}/{}'.format(commit.host, commit.project)
  checkout_path = api.path['start_dir'].join('checkout')
  api.git.checkout(url=url, ref=commit.ref, path=checkout_path)

  # Get the set of unique 'bucket:builder' ids.
  # TODO(IN-1239): Collect build ids from TryjobVerifiers also.
  builders = frozenset([
      '{}:{}'.format(builder.bucket, builder.builder)
      for builder in spec.triggers.builders
  ])

  affected_recipes = get_affected_recipes(api)
  # TODO(IN-1239) use affected_recipes to filter builders

  # Spawn and collect all child builds. Do so within the recipes repository
  # (required for the 'edit-recipe-bundle' step).
  with api.context(cwd=recipes_path):
    subbuild_ids = []
    for b in builders:
      res = api.led('get-builder', b).then('edit-recipe-bundle').then('launch')
      subbuild_ids.append(res.result['swarming']['task_id'])

  # TODO(IN-1239) Create build steps and use api.cq to collect results.
  # For now, faking the results of swarming.collect into looking like steps.
  # Can't use cq.record_triggered_build_ids because the swarming hash is not
  # a build id. Eventually should be able to create builds on the fly that
  # then launch swarming jobs.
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
  led_step_data = (
      api.step_data(
          'led get-builder', stdout=api.json.output({'task_data': 'foo'})) +
      api.step_data(
          'led launch',
          stdout=api.json.output({
              'swarming': {
                  'host_name': 'chromium-swarm.appspot.com',
                  'task_id': 'deadbeef',
              }
          })))

  yield (api.test('cq_try') +
         api.gitiles.refs('refs', ['refs/heads/master', 'c' * 40]) +
         api.spec.spec_loaded_ok(
             step_name='load spec.build_init',
             message=pb.Presubmit(
                 triggers=pb.Triggers(builders=[
                     build_pb2.BuilderID(
                         project="fuchsia",
                         bucket="try",
                         builder="fuchsia-x64-release",
                     )
                 ]))) +
         led_step_data +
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

  failed_task_result = api.swarming.task_result(
      failure=True,
      id='1',
      name='failed-task',
      state=api.swarming.TaskState.COMPLETED,
  )
  passed_task_result = api.swarming.task_result(
      id='2',
      name='passed-task',
      state=api.swarming.TaskState.COMPLETED,
  )
  def collect_step_data(results):
    return api.override_step_data('collect', api.swarming.collect(results))

  yield (
    api.test('single buildbucket trigger') +
    props +
    ci_build +
    led_step_data +
    collect_step_data([passed_task_result]) +
    api.spec.spec_loaded_ok(
      step_name='load spec.build_init',
      message=pb.Presubmit(
        triggers=pb.Triggers(
          builders=[
            build_pb2.BuilderID(
              project="fuchsia",
              bucket="try",
              builder="fuchsia-x64-release",
            )
          ]
        )
      )
    )
  )

  yield (
    api.test('some failed tasks') +
    props +
    ci_build +
    led_step_data +
    collect_step_data([passed_task_result, failed_task_result]) +
    api.spec.spec_loaded_ok(
      step_name='load spec.build_init',
      message=pb.Presubmit(
        triggers=pb.Triggers(
          builders=[
            build_pb2.BuilderID(
              project="fuchsia",
              bucket="try",
              builder="fuchsia-x64-release",
            )
          ]
        )
      )
    )
  )
  #yapf:enable
