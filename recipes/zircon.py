# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for running zircon host tests.

This recipe is legacy and is a stripped-down version of one that used to build
the standalone zircon build and run all of its tests.

 crbug.com/fuchsia/3329 tracks having the zircon build provide metadata for the
 host tests through to the fuchsia build, at which pointthe host test logic can
 be removed from here.

When this issue is resolved, this recipe may be deleted outright.
"""

from recipe_engine.config import Enum, List
from recipe_engine.recipe_api import Property, StepFailure

DEPS = [
    'infra/build',
    'infra/checkout',
    'infra/fuchsia',
    'infra/jiri',
    'infra/testing',
    'recipe_engine/buildbucket',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/platform',
    'recipe_engine/properties',
    'recipe_engine/raw_io',
    'recipe_engine/step',
]

PROPERTIES = {
    'project':
        Property(kind=str, help='Jiri remote manifest project', default=None),
    'manifest':
        Property(kind=str, help='Jiri manifest to use'),
    'remote':
        Property(kind=str, help='Remote manifest repository'),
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


def RunTestsOnHost(api, zircon_build_dir):
  """Runs host tests.

  Args:
    zircon_build_dir (Path): Path to the zircon_build directory.
  Returns:
    A FuchsiaTestResults representing the completed test.
  """
  runtests = zircon_build_dir.join('tools', 'runtests')
  host_test_dir = zircon_build_dir.join('host_tests')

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
        from_fuchsia=False,
        results_dir=test_results_dir,
        zircon_kernel_log=None,  # We did not run tests on target.
        outputs=test_results_map,
        api=api,
    )
    api.testing.analyze_test_results(test_results)
    return test_results


def RunSteps(api, project, manifest, remote, variants):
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
        target='x64',
        build_type='debug',
        product='products/bringup.gni',
        variants=variants,
    )

    api.build.ninja(
        checkout_root=api.path['start_dir'],
        gn_results=gn_results,
        zircon_targets=['tools', 'legacy-host_tests'])

  test_results = RunTestsOnHost(api, gn_results.zircon_build_dir)
  test_results.raise_failures()


def GenTests(api):
  ci_build = api.buildbucket.ci_build(
      git_repo='https://fuchsia.googlesource.com/fuchsia',)

  yield (api.test('host_tests') + ci_build + api.properties(
      project='zircon',
      manifest='manifest',
      remote='https://fuchsia.googlesource.com/fuchsia',
      target='x64',
      variants=['clang'],
  ))
