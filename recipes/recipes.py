# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for testing Recipes."""

import os
import re

import attr
from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.go.chromium.org.luci.buildbucket.proto import rpc as rpc_pb2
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
    'unittest_only':
        Property(kind=bool, help='Finish after unit tests', default=False),
}

BROKEN_BUILDERS = {
    # TODO(SCN-1286) Re-enable when working.
    'fuchsia/try/topaz-x64-perf-dawson_canyon',
    # TODO(LE-740) Re-enable when working.
    'fuchsia/try/peridot-x64-perf-dawson_canyon',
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
          commit='HEAD',
          test_data=[
              'recipes/fuchsia.py',
              'recipes/foo',
              'recipes/non_expected_json_file.json',
              'recipe_modules/foo/full.expected/bar.json',
          ])
    parent_step.presentation.logs['changed files (raw)'] = changed_files

    def is_expected_json(path):
      # We want to ignore expected JSON files--they won't affect how recipes
      # run. It's possible there are JSON files used as data for recipes
      # instead of as expected test outputs, so determine which files to
      # ignore very narrowly.
      return (
          os.path.splitext(path)[1] == '.json' and
          os.path.dirname(path).endswith('.expected'))

    filtered_changed_files = [
        x for x in changed_files if not is_expected_json(x)]
    parent_step.presentation.logs['changed files (filtered)'] = (
        filtered_changed_files or ['no changed files'])

    res = api.step('recipes-analyze', [
        recipes_path.join('recipes.py'), 'analyze',
        api.json.input({
            'recipes': recipes,
            'files': filtered_changed_files
        }),
        api.json.output()
    ])

    affected_recipes = res.json.output['recipes']
    parent_step.presentation.logs['affected recipes'] = affected_recipes

    return affected_recipes


@attr.s
class Build(object):
  name = attr.ib()
  _data = attr.ib()
  recipe = attr.ib()
  swarming_host = attr.ib(default=None)
  swarming_id = attr.ib(default=None)

  def include_cl(self, cl):
    self._data = self._data.then('edit-cr-cl', cl)

  def include_recipe_bundle(self):
    self._data = self._data.then('edit-recipe-bundle')

  def launch(self):
    res = self._data.then('launch')

    # Grabbing link from substep to show in unexpanded main step.  The led
    # module has very similar code, but getting to that link requires
    # expanding this step in the UI.
    # https://chromium.googlesource.com/infra/luci/recipes-py/+/c311cdcc/recipe_modules/led/api.py#83
    self.swarming_host = res.result['swarming']['host_name']
    self.swarming_id = res.result['swarming']['task_id']

  @property
  def swarming_link(self):
    return 'https://{}/task?id={}'.format(self.swarming_host, self.swarming_id)


def create_build(api, name):
  predicate = rpc_pb2.BuildPredicate()
  (predicate.builder.project,
   predicate.builder.bucket,
   predicate.builder.builder) = name.split('/')
  predicate.status = common_pb2.SUCCESS

  builds = api.buildbucket.search(predicate, limit=1)
  assert len(builds) == 1

  data = api.led('get-build', builds[0].id)

  data.result['top_level']['name'] = name

  recipes = set()
  for slice_ in data.result['job_slices']:
    recipes.add(slice_['userland']['recipe_properties']['recipe'])
  assert len(recipes) == 1

  build = Build(name=name, data=data, recipe=recipes.pop())

  # If this build is being triggered from a change to this recipe, we need
  # to explicitly pass a CL. The most recent passing run of
  # fuchsia.try/recipes could take anywhere from about three to 75 minutes,
  # and the three minute version does not test much of what this recipe
  # actually does. In that case alter the build to run on a specific CL
  # that modifies the cobalt recipe alone. (The cobalt build usually takes
  # less than 10 minutes.)
  if build.recipe == 'recipes':
    build.include_cl('https://fuchsia-review.googlesource.com/c/303171')

  return build


def RunSteps(api, project, manifest, remote, unittest_only):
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

  if unittest_only:
    return

  builders = sorted(x
                    for x in api.commit_queue.all_tryjobs()
                    if x not in BROKEN_BUILDERS)
  step = api.step('normalized_tryjobs', None)
  step.presentation.logs['tryjobs'] = builders

  affected_recipes = get_affected_recipes(api)

  builds = {}
  with api.step.nest('get builders') as nest:
    with api.context(cwd=recipes_path):
      for b in builders:
        with api.step.nest(b) as parent_step:
          build = create_build(api, b)
          parent_step.presentation.logs['recipe_used'] = [build.recipe]

          if build.recipe in affected_recipes:
            parent_step.step_summary_text = 'SELECTED'
            builds[build.name] = build
          else:
            parent_step.step_summary_text = 'skipped'
    nest.step_summary_text = 'selected {} builds'.format(len(builds))

  # Spawn and collect all child builds.
  with api.step.nest('configure and launch builds') as nest:
    for _, build in sorted(builds.iteritems()):
      with api.step.nest(build.name) as parent_step:
        with api.context(cwd=recipes_path):
          build.include_recipe_bundle()

        build.launch()

        parent_step.presentation.links['Swarming task'] = build.swarming_link

    nest.presentation.step_summary_text = 'launched {} builds'.format(
        len(builds))

  def collect(builds, name):
    # TODO(IN-1239) Create build steps and use api.cq to collect results.
    # For now, faking the results of swarming.collect into looking like steps.
    # Can't use cq.record_triggered_build_ids because the swarming hash is not
    # a build id. Eventually should be able to create builds on the fly that
    # then launch swarming jobs.
    with api.step.nest(name):
      results = []
      task_ids = [x.swarming_id for x in builds.itervalues()]
      if task_ids:
        results = api.swarming.collect('collect', task_ids)

      failed = [task for task in results if not task.success]
      passed = [task for task in results if task.success]

      def create_result_step(task, passed):
        step = api.step(task.name, None)
        step.presentation.links['Swarming task'] = (
            builds[task.name].swarming_link)
        step.presentation.status = (
            api.step.SUCCESS if passed else api.step.FAILURE)

      with api.step.nest('passed builds') as parent_step:
        for task in passed:
          create_result_step(task, passed=True)
        parent_step.presentation.step_summary_text = '{} PASSES'.format(
            len(passed))

      with api.step.nest('failed builds') as parent_step:
        for task in failed:
          create_result_step(task, passed=False)
        parent_step.presentation.step_summary_text = '{} FAILURES'.format(
            len(failed))

      return {x.name for x in failed}

  failed = collect(builds, 'attempt 1')
  if not failed:
    return

  failed_builds = {x.name: x for x in builds.itervalues() if x.name in failed}

  # Spawn and collect all child builds.
  with api.step.nest('relaunch failed builds') as relaunch_step:
    for _, build in sorted(failed_builds.iteritems()):
      with api.step.nest(build.name) as parent_step:
        build.launch()
        parent_step.presentation.links['Swarming task'] = build.swarming_link
    relaunch_step.presentation.step_summary_text = 'launched {} builds'.format(
        len(failed_builds))

  failed = collect(failed_builds, 'attempt 2')
  if failed:
    raise api.step.StepFailure(
        'subbuild(s) failed: {}'.format(', '.join(failed)))


def GenTests(api):
  # yapf:disable
  def build_led_data(name, recipe, task_id=0, skip=False, flake=False):
    result = api.buildbucket.simulated_search_results(
        [build_pb2.Build(id=37, status=common_pb2.SUCCESS)],
        'get builders.{}.buildbucket.search'.format(name))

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

    result += api.step_data(
        'get builders.{}.led get-build'.format(name),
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

    if flake:
      result += api.step_data(
          'relaunch failed builds.{}.led launch'.format(name),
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
         build_led_data('fuchsia/try/fuchsia-x64-debug',
                        'fuchsia',
                        skip=True) +
         build_led_data('fuchsia/try/fuchsia-arm64-debug',
                        'fuchsia',
                        skip=True) +
         build_led_data('fuchsia/try/cobalt-x64-linux',
                        'cobalt',
                        skip=True) +
         api.buildbucket.try_build(
             git_repo='https://fuchsia.googlesource.com/infra/recipes') +
         api.properties.tryserver(
             manifest='manifest/minimal',
             remote='https://fuchsia.googlesource.com/infra/recipes',
         ))

  def props(unittest_only=False):
    return api.properties(
        project='garnet',
        manifest='manifest/garnet',
        remote='https://fuchsia.googlesource.com/garnet',
        import_in='manifest/third_party',
        import_from='zircon',
        unittest_only=unittest_only)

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

  def collect_step_data(results, attempt_num=1):
    return api.override_step_data('attempt {}.collect'.format(attempt_num),
                                  api.swarming.collect(results))

  yield (
      api.test('two_pass_one_skip') +
      props() +
      ci_build +
      api.commit_queue.test_data() +
      affected_recipes_data(['fuchsia']) +
      build_led_data('fuchsia/try/cobalt-x64-linux',
                     'cobalt',
                     skip=True) +
      build_led_data('fuchsia/try/fuchsia-x64-debug',
                     'fuchsia',
                     task_id='deadbeef') +
      build_led_data('fuchsia/try/fuchsia-arm64-debug',
                     'fuchsia',
                     task_id='defaced') +
      collect_step_data([task_result('fuchsia/try/fuchsia-x64-debug'),
                         task_result('fuchsia/try/fuchsia-arm64-debug')]))

  yield (
      api.test('one_pass_one_fail_one_skip') +
      props() +
      ci_build +
      api.commit_queue.test_data() +
      affected_recipes_data(['fuchsia']) +
      build_led_data('fuchsia/try/cobalt-x64-linux',
                     'cobalt',
                     skip=True) +
      build_led_data('fuchsia/try/fuchsia-x64-debug',
                     'fuchsia',
                     task_id='deadbeef') +
      build_led_data('fuchsia/try/fuchsia-arm64-debug',
                     'fuchsia',
                     task_id='defaced',
                     flake=True) +
      collect_step_data([task_result('fuchsia/try/fuchsia-x64-debug'),
                         task_result('fuchsia/try/fuchsia-arm64-debug',
                                     failed=True)]) +
      collect_step_data([task_result('fuchsia/try/fuchsia-arm64-debug',
                                     failed=True)],
                        attempt_num=2))

  yield (
      api.test('one_pass_one_flake_one_skip') +
      props() +
      ci_build +
      api.commit_queue.test_data() +
      affected_recipes_data(['fuchsia']) +
      build_led_data('fuchsia/try/cobalt-x64-linux',
                     'cobalt',
                     skip=True) +
      build_led_data('fuchsia/try/fuchsia-x64-debug',
                     'fuchsia',
                     task_id='deadbeef') +
      build_led_data('fuchsia/try/fuchsia-arm64-debug',
                     'fuchsia',
                     task_id='defaced',
                     flake=True) +
      collect_step_data([task_result('fuchsia/try/fuchsia-x64-debug'),
                         task_result('fuchsia/try/fuchsia-arm64-debug',
                                     failed=True)]) +
      collect_step_data([task_result('fuchsia/try/fuchsia-arm64-debug')],
                        attempt_num=2))

  yield (
      api.test('fuchsia_recipe_unaffected') +
      props() +
      ci_build +
      api.commit_queue.test_data() +
      affected_recipes_data(['qemu']) +
      build_led_data('fuchsia/try/cobalt-x64-linux',
                     'cobalt',
                     skip=True) +
      build_led_data('fuchsia/try/fuchsia-x64-debug',
                     'fuchsia',
                     skip=True) +
      build_led_data('fuchsia/try/fuchsia-arm64-debug',
                     'fuchsia',
                     skip=True))

  yield (
      api.test('recipes') +
      props() +
      ci_build +
      api.commit_queue.test_data('recipes-only') +
      affected_recipes_data(['recipes']) +
      build_led_data('fuchsia/try/recipes',
                     'recipes',
                     task_id='deadbeef') +
      collect_step_data([task_result('fuchsia/try/recipes')]))

  yield (
      api.test('unittest_only') +
      props(unittest_only=True) +
      ci_build)

  # yapf:enable
