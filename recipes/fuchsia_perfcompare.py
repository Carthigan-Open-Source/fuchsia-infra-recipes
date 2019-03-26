# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for comparing performance between two revisions of Fuchsia."""

from recipe_engine.config import Enum, List, Single
from recipe_engine.recipe_api import Property

TARGETS = ['arm64', 'x64']

BUILD_TYPES = ['debug', 'release', 'thinlto', 'lto']

DEVICES = ['QEMU', 'Intel NUC Kit NUC6i3SYK', 'Intel NUC Kit NUC7i5DNHE', 'Khadas Vim2 Max',]

DEPS = [
    'infra/build',
    'infra/checkout',
    'infra/fuchsia',
    'infra/testing',
    'recipe_engine/buildbucket',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/python',
    'recipe_engine/raw_io',
    'recipe_engine/step',
    'recipe_engine/time',
]

PROPERTIES = {
    'project':
        Property(kind=str, help='Jiri remote manifest project', default=None),
    'manifest':
        Property(kind=str, help='Jiri manifest to use'),
    'remote':
        Property(kind=str, help='Remote manifest repository'),
    'repo':
        Property(kind=str, help='Repo to checkout, build, and test', default=None),
    'target':
        Property(kind=Enum(*TARGETS), help='Target to build'),
    'build_type':
        Property(
            kind=Enum(*BUILD_TYPES), help='The build type', default='debug'),
    'packages':
        Property(kind=List(basestring), help='Packages to build', default=[]),
    'variants':
        Property(
            kind=List(basestring),
            help='--variant arguments to GN in `select_variant`',
            default=[]),
    'gn_args':
        Property(
            kind=List(basestring), help='Extra args to pass to GN', default=[]),
    'ninja_targets':
        Property(
            kind=List(basestring),
            help='Extra target args to pass to ninja',
            default=[]),
    'board':
        Property(kind=str, help='Board to build', default=None),
    'product':
        Property(kind=str, help='Product to build', default=None),
    'test_pool':
        Property(
            kind=str,
            help='Swarming pool from which a test task will be drawn',
            default='fuchsia.tests'),
    'device_type':
        Property(
            kind=str,
            help='The type of device to execute tests on, if the value is'
            ' not QEMU it will be passed to Swarming as the device_type'
            ' dimension',
            default='QEMU'),
    'pave':
        Property(
            kind=bool,
            help='Whether to pave images the device for testing. (Ignored if'
            ' device_type == QEMU)',
            default=True),
    'test_timeout_secs':
        Property(
            kind=Single((int, float)),
            help='How long to wait until timing out on tests',
            default=40 * 60),
}


def GitRevParse(api, desc, repo_path, rev):
  with api.context(cwd=api.path['start_dir'].join(repo_path)):
    result = api.step(desc, ['git', 'rev-parse', rev],
                      stdout=api.raw_io.output())
    return result.stdout.strip()


def GitCheckout(api, repo_path, rev):
  with api.context(cwd=api.path['start_dir'].join(repo_path)):
    api.step('git checkout', ['git', 'checkout', rev])


# Run "git log" on the repo of the change being tested, to list the most
# recent commits there.  This is to help developers debug the bot run and
# understand what it is testing.  The change will often be rebased onto
# tip-of-tree; the step records what the change was rebased onto.
def GitLog(api, repo_path):
  with api.context(cwd=api.path['start_dir'].join(repo_path)):
    api.step('git log for debugging', ['git', 'log', '--max-count=10'])


def RunSteps(api, project, manifest, remote, repo, target, build_type, packages,
             variants, gn_args, ninja_targets, test_pool, device_type, pave,
             board, product, test_timeout_secs):
  checkout = api.checkout.fuchsia_with_options(
      path=api.path['start_dir'],
      build=api.buildbucket.build,
      manifest=manifest,
      remote=remote,
      project=project,
  )

  snapshot_target = 'obj/build/images/system.snapshot'
  ninja_targets = list(ninja_targets)
  ninja_targets.append(snapshot_target)

  # We use dummy arguments here that get passed to catapult_converter
  # because the perfcompare bot does not use the Catapult Dashboard
  # files that catapult_converter produces.
  test_cmds = [
      ' '.join([
          '/pkgfs/packages/garnet_benchmarks/0/bin/benchmarks_perfcompare.sh',
          api.testing.results_dir_on_target,
          '--catapult-converter-args',
          '--bots', 'dummy_bots',
          '--masters', 'dummy_masters',
          '--execution-timestamp-ms', '1', # Dummy timestamp
          '--log-url', 'dummy_url'])
  ]

  def TestVersion(before_or_after, git_rev):
    with api.step.nest(before_or_after):
      GitCheckout(api, repo, git_rev)
      build = api.build.with_options(
          build_dir=api.path['start_dir'].join('out'),
          checkout=checkout,
          target=target,
          build_type=build_type,
          packages=packages,
          variants=variants,
          gn_args=gn_args,
          ninja_targets=ninja_targets,
          board=board,
          product=product,
      )
      # Make a copy of the binary size data.
      snapshot_file = build.fuchsia_build_dir.join(snapshot_target)
      copied_file = api.path['start_dir'].join('snapshot_%s' % before_or_after)
      api.step('copy binary size data', ['cp', snapshot_file, copied_file])
      # Copy the results data into the logs.
      api.step('binary size data', ['cat', snapshot_file])

      build_artifacts = build.get_artifacts()
      test_results = api.testing.deprecated_test(
          build_artifacts=build_artifacts,
          pool=test_pool,
          pave=pave,
          test_cmds=test_cmds,
          device_type=device_type,
          timeout_secs=test_timeout_secs,
          # TODO(PT-119): Force perf tests to run on NUCs in 1842.  Newer NUCs have
          # a slightly slower drive which appears to be effecting the large writes
          # that some perf tests perform.
          extra_dimensions={
              'zone': 'cloud',
          },
      )
      # Make a copy of the perf test results directory.
      copied_dir = api.path['start_dir'].join('perf_results_%s'
                                              % before_or_after)
      api.step('copy perf test results', ['cp', '-r', test_results.results_dir,
                                          copied_dir])

      return {'binary_size_data_file': copied_file,
              'perf_test_results_dir': copied_dir}

  rev_before = GitRevParse(api, 'get "before" revision', repo, 'HEAD^')
  rev_after = GitRevParse(api, 'get "after" revision', repo, 'HEAD')
  GitLog(api, repo)
  results_before = TestVersion('before', rev_before)
  results_after = TestVersion('after', rev_after)
  # Runs with the checkout in the "after" state.
  perfcompare_tool = api.path['start_dir'].join(
      'garnet/bin/perfcompare/perfcompare.py')
  api.python('compare binary sizes before and after',
             perfcompare_tool,
             ['compare_sizes',
              results_before['binary_size_data_file'],
              results_after['binary_size_data_file']])
  api.python('compare perf test results before and after',
             perfcompare_tool,
             ['compare_perf',
              results_before['perf_test_results_dir'],
              results_after['perf_test_results_dir']])


def GenTests(api):
  # Since the recipe above runs Fuchsia twice (for the "before" and "after"
  # builds), adjust the dummy output to contain two sets of results.
  step = api.fuchsia.tasks_step_data(api.fuchsia.m.swarming.task_result(
      id='1', name='test', outputs=['output.fs']))
  step.step_data['before.collect'] = step.step_data['collect']
  step.step_data['after.collect'] = step.step_data['collect']
  del step.step_data['collect']

  yield api.fuchsia.test(
      'successful_run',
      properties=dict(
        run_tests=True,
      ),
      clear_default_steps=True,
      steps=[step],
    )
