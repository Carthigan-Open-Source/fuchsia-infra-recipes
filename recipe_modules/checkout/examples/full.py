# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property
import collections

DEPS = [
    'infra/checkout',
    'infra/jiri',
    'recipe_engine/buildbucket',
    'recipe_engine/json',
    'recipe_engine/properties',
    'recipe_engine/path',
]

PROPERTIES = {
    'project':
        Property(kind=str, help='The git project', default='garnet'),
    'override':
        Property(kind=bool, help='Whether to override $project', default=False),
    'checkout_from_snapshot':
        Property(kind=bool, help='Checkout from snapshot', default=False),
}


def RunSteps(api, project, override, checkout_from_snapshot):
  build = api.buildbucket.build
  if checkout_from_snapshot:
    if api.properties.get('tryjob'):
      assert len(build.input.gerrit_changes) == 1
      checkout = api.checkout.checkout_patched_snapshot(
          path=api.path['start_dir'],
          gerrit_change=build.input.gerrit_changes[0])
    else:
      checkout = api.checkout.checkout_snapshot(
          path=api.path['start_dir'],
          gitiles_commit=build.input.gitiles_commit)
  else:
    checkout = api.checkout.deprecated_fuchsia_checkout(
        path=api.path['start_dir'],
        build=build,
        manifest='minimal',
        remote='https://fuchsia.googlesource.com/manifest',
        project=project,
    )
  assert checkout.root_dir
  assert checkout.snapshot_file
  checkout.upload_results('gcs_bucket')


def GenTests(api):
  yield api.checkout.test('default')

  yield api.checkout.test(
      'global_integration_tryjob',
      properties=dict(
          project='integration',
          override=False,
          tryjob=True,
      ),
  )

  yield api.checkout.test(
      'global_integration_ci',
      properties=dict(
          project='integration',
          override=False,
          tryjob=False,
          bucket='global',
      ),
  )

  yield api.checkout.test(
      'local_integration_tryjob',
      properties=dict(
          project='garnet',
          override=True,
          tryjob=True,
      ),
  )

  yield api.checkout.test(
      'local_integration_ci',
      properties=dict(
          project='garnet',
          override=True,
          tryjob=False,
      ),
  )

  yield api.checkout.test(
      'tryjob_with_patchfile',
      properties=dict(
          project='garnet',
          tryjob=True,
      ),
      patchfile=[{
          'ref': 'refs/changes/cc/aabbcc/1',
          'host': 'example-review.googlesource.com',
          'project': 'not_garnet'
      }])

  yield api.checkout.test(
      'fail_to_patch_over_gerrit_change',
      properties=dict(
          project='garnet',
          tryjob=True,
      ),
      patchfile=[{
          'ref': 'refs/changes/cc/aabbcc/1',
          'host': 'fuchsia-review.googlesource.com',
          'project': 'garnet',
      }])

  yield api.checkout.test(
      'fail_to_patch_same_project_many_times',
      properties=dict(
          project='garnet',
          tryjob=True,
      ),
      patchfile=[{
          'ref': 'refs/changes/cc/aabbcc/1',
          'host': 'fuchsia-review.googlesource.com',
          'project': 'zircon',
      }, {
          'ref': 'refs/changes/ff/ddeeff/2',
          'host': 'fuchsia-review.googlesource.com',
          'project': 'zircon',
      }])

  yield api.checkout.test(
      'when_patchfile_host_has_protocol',
      properties=dict(
          project='garnet',
          tryjob=True,
      ),
      patchfile=[{
          'ref': 'refs/changes/cc/aabbcc/1',
          'host': 'https://fuchsia-review.googlesource.com',
          'project': 'zircon',
      }])

  yield api.checkout.test(
      'should_ignore_patches_for_non_dependant_projects',
      properties=dict(
          project='zircon',
          tryjob=True,
      ),
      patchfile=[{
          'ref': 'refs/changes/cc/aabbcc/1',
          'host': 'https://fuchsia-review.googlesource.com',
          'project': 'topaz',
          # TODO(tonglisayhi): Figure out a way to inject this step_data with
          # whatever nesting this step is
      }]) + api.step_data('checkout.jiri project', api.json.output([]))

  yield api.checkout.test(
      'from_snapshot_tryjob',
      properties=dict(
          project='garnet',
          tryjob=True,
          checkout_from_snapshot=True,
      ),
      paths=[api.path['cleanup'].join('snapshot_repo', 'cherrypick.json')],
  ) + api.jiri.read_manifest_element(
      api=api,
      manifest=api.path['cleanup'].join('snapshot_repo', 'snapshot'),
      element_type='project',
      element_name='topaz',
      test_output={'path': 'topaz'})

  yield api.checkout.test(
      'from_snapshot_not_tryjob',
      properties=dict(
          project='garnet',
          tryjob=False,
          checkout_from_snapshot=True,
      ),
      paths=[api.path['cleanup'].join('snapshot_repo', 'cherrypick.json')],
  ) + api.jiri.read_manifest_element(
      api=api,
      manifest=api.path['cleanup'].join('snapshot_repo', 'snapshot'),
      element_type='project',
      element_name='topaz',
      test_output={'path': 'topaz'})

