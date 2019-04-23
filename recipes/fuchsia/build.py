# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia and isolating build artifacts."""

from recipe_engine.config import Enum, List, Set, Single
from recipe_engine.recipe_api import Property

#TODO Make this constant importable for fuchsia.py and fuchsia_new.py
BUILD_ARTIFACT_HASH_PROPERTY = 'build_artifact_hash'

DEPS = [
    'infra/build',
    'infra/checkout',
    'infra/testsharder',
    'recipe_engine/buildbucket',
    'recipe_engine/cipd',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/isolated',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/python',
    'recipe_engine/step',
]

PROPERTIES = {
    'gcs_bucket':
    Property(
        kind=str,
        help='GCS bucket for uploading checkout, build, and test results',
        default=''),
    'parent_id':
    Property(kind=str, help='Parent build\'s buildbucket id', default=None),
}


def RunSteps(api, gcs_bucket, parent_id):
    tryjob = api.properties.get('tryjob')
    upload_results = not tryjob and gcs_bucket
    checkout = api.checkout()

    if upload_results:
        checkout.upload_results(gcs_bucket, parent_id)

    # We can only derive repo from buildbucket when triggered in CI or CQ;
    # validate the checkout then.
    bb_input = api.buildbucket.build_input
    if len(bb_input.gerrit_changes) > 0 or bb_input.gitiles_commit.project:
      if len(bb_input.gerrit_changes) > 0:
        repo = bb_input.gerrit_changes[0].project
      else:
        repo = bb_input.gitiles_commit.project
      with api.step.nest('validate checkout'):
        api.python(
            'validate FIDL namespaces',
            api.path['start_dir'].join('scripts', 'style',
                                       'verify-fidl-libraries.py'),
            args=['--repo', repo if repo != 'fuchsia' else './'],
        )

    collect_build_metrics = upload_results
    # If we are only running host-side tests then we do not need the full
    # set of images used to boot and test fuchsia.
    build_images = (not api.build.run_host_tests or api.build.run_tests)

    build = api.build(checkout, collect_build_metrics, build_images)

    if api.build.run_host_tests:
        host_test_results = api.build.test_on_host(build)
        host_test_results.raise_failures()

    if upload_results:
        build.upload_results(gcs_bucket=gcs_bucket, build_id=parent_id)

    # Run the testsharder to collect test specifications and shard them.
    # Always create shards regardless test_in_shards in true or not.
    shards = api.testsharder.execute(
        'create test shards',
        build_dir=build.fuchsia_build_dir,
        tags=api.build.environment_tags,
    )

    build_artifacts = build.get_artifacts(shards)
    if api.build.run_tests:
        build_artifact_hash = build_artifacts.isolate(api)
        step_result = api.step('logging build_artifact_hash', cmd=None)
        step_result.presentation.properties[
            BUILD_ARTIFACT_HASH_PROPERTY] = build_artifact_hash

    # If run_tests is true, then tests are included in the image, and we only care
    # about the size of the production image without tests.
    if build_artifacts.build_type == 'release' and not (
            api.build.run_tests or api.build.run_host_tests):
        build.check_storage_sparse_size()


def GenTests(api):
    yield api.checkout.test(
        'run_host_test',
        tryjob=False,
        properties=dict(
            {
                'gcs_bucket': 'fuchsia-infra',
                'checkout.project': 'integration',
                'checkout.manifest': 'minimal',
                'checkout.remote': 'https://fuchsia.googlesource.com/manifest',
                'experimental.builder_tester': True,
            })) + api.build.test(
                'default',
                properties=dict({
                    'build.run_host_tests': True,
                }),
                create_shards=False)

    yield api.checkout.test(
        'default',
        tryjob=False,
        properties=dict(
            {
                'gcs_bucket': 'fuchsia-infra',
                'checkout.project': 'integration',
                'checkout.manifest': 'minimal',
                'checkout.remote': 'https://fuchsia.googlesource.com/manifest',
                'experimental.builder_tester': True,
            })) + api.build.test(
                'default', properties=dict({
                    'build.run_tests': True,
                }))
    yield api.checkout.test(
        'default_cq',
        tryjob=True,
        properties=dict(
            {
                'gcs_bucket': 'fuchsia-infra',
                'checkout.project': 'integration',
                'checkout.manifest': 'minimal',
                'checkout.remote': 'https://fuchsia.googlesource.com/manifest',
                'experimental.builder_tester': True,
            })) + api.build.test(
                'default_cq',
                tryjob=True,
                properties=dict({
                    'build.run_tests': True,
                }))

    yield api.checkout.test(
        'build_type_release_not_run_tests',
        tryjob=False,
        properties=dict(
            {
                'gcs_bucket': 'fuchsia-infra',
                'checkout.project': 'integration',
                'checkout.manifest': 'minimal',
                'checkout.remote': 'https://fuchsia.googlesource.com/manifest',
                'experimental.builder_tester': True,
            })) + api.build.test(
                'default', properties=dict({
                    'build.build_type': 'release',
                }))

    yield api.checkout.test(
        'repo_is_fuchsia',
        tryjob=False,
        properties=dict(
            {
                'gcs_bucket': 'fuchsia-infra',
                'checkout.project': 'integration',
                'checkout.manifest': 'minimal',
                'checkout.remote': 'https://fuchsia.googlesource.com/manifest',
                'experimental.builder_tester': True,
            })) + api.build.test('default')
