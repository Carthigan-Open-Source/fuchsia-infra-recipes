# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia and isolating build artifacts."""

from google.protobuf import json_format

from PB.infra.fuchsia import Fuchsia
from recipe_engine.recipe_api import Property

#TODO Make this constant importable for fuchsia.py and fuchsia_new.py
BUILD_ARTIFACT_HASH_PROPERTY = 'build_artifact_hash'

TEST_MULTIPLIER_KEY = 'MULTIPLY'

# These represent the location of the isolated hash in the output of this
# recipe when building SDK archives. Must be kept in sync with sdk.py.
ISOLATE_STEP_NAME = 'isolate artifacts'
ISOLATED_OUTPUT_KEY = 'isolated_output_hash'

DEPS = [
    'infra/assembly',
    'infra/build',
    'infra/buildbucket_util',
    'infra/checkout',
    'infra/git',
    'infra/jiri',
    'infra/jsonutil',
    'infra/spec',
    'infra/testsharder',
    'infra/upload_debug_symbols',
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
    'parent_id':
        Property(
            kind=str,
            help='Parent build\'s buildbucket or led id',
            default=None),
    'spec_msg':
        Property(
            kind=str,
            help='JSON encoded Fuchsia protocol buffer message',
            default=None),
}


def RunSteps(api, parent_id, spec_msg):
  with api.step.nest('parse spec') as step:
    spec = Fuchsia()
    json_format.Parse(spec_msg, spec)
    # Convert the JSON back into a string to ensure it's nicely formatted for
    # viewing.
    step.presentation.logs['spec_msg'] = json_format.MessageToJson(
        spec, preserving_proto_field_name=True).splitlines()

  upload_results = bool(spec.gcs_bucket)
  checkout = api.checkout.from_spec(spec.checkout)

  if upload_results:
    checkout.upload_results(spec.gcs_bucket, namespace=parent_id)

  # We can only derive repo from buildbucket when triggered in CI or CQ;
  # validate the checkout then.
  bb_input = api.buildbucket.build_input
  if bb_input.gerrit_changes or bb_input.gitiles_commit.project:
    if bb_input.gerrit_changes:
      project = bb_input.gerrit_changes[0].project
    else:
      project = bb_input.gitiles_commit.project
    with api.step.nest('validate checkout'), api.context(cwd=checkout.root_dir):
      repo_path = api.jiri.project(projects=[project]).json.output[0]['path']
      api.python(
          'validate FIDL namespaces',
          checkout.root_dir.join('scripts', 'style',
                                 'verify-fidl-libraries.py'),
          args=['--repo', repo_path],
      )

  collect_build_metrics = bool(upload_results)
  # Build infratools.
  spec.build.ninja_targets.append('bundles:infratools')
  # If SDK subbuild, set SDK ID to parent ID.
  sdk_id = parent_id if spec.build.sdk_subbuild else None
  build = api.build.from_spec(
      spec.build,
      checkout,
      collect_build_metrics,
      sdk_id=sdk_id,
      gcs_bucket=spec.gcs_bucket)

  # In SDK subbuild mode, isolate SDK archive and ninja targets.
  if spec.build.sdk_subbuild:
    sdk_archive_path = build.fuchsia_build_dir.join('sdk', 'archive')
    isolated = api.isolated.isolated(sdk_archive_path)
    sdk_ninja_targets = [
        target for target in spec.build.ninja_targets
        if target.startswith('sdk/archive')
    ]
    for ninja_target in sdk_ninja_targets:
      isolated.add_file(
          path=build.fuchsia_build_dir.join(*ninja_target.split('/')))
    sdk_archive_isolated_hash = isolated.archive(ISOLATE_STEP_NAME)
    api.step.active_result.presentation.properties[
        ISOLATED_OUTPUT_KEY] = sdk_archive_isolated_hash

  if spec.build.debug_symbol_bucket:
    build.upload_debug_symbols(
        debug_symbol_bucket=spec.build.debug_symbol_bucket,
        gcs_bucket=spec.gcs_bucket if upload_results else None,
        namespace=parent_id,
    )

  if spec.build.artifact_gcs_bucket:
    api.assembly.upload(
        'upload artifacts',
        build,
        gcs_bucket=spec.build.artifact_gcs_bucket,
    )

  if upload_results:
    build.upload_results(
        gcs_bucket=spec.gcs_bucket,
        namespace=parent_id,
    )

  # Check for properly formatted JSON in commit message before build
  multipliers_path = None
  if bb_input.gerrit_changes and spec.test.test_in_shards:
    with api.step.nest('test multipliers'):
      # Get project dir for gerrit change from source manifest
      gerrit_change = bb_input.gerrit_changes[0]
      project_dir = checkout.root_dir
      repo_url = 'https://%s/%s' % (gerrit_change.host.replace(
          '-review', ''), gerrit_change.project)
      dirs = checkout.source_manifest['directories']
      for d in dirs:
        if dirs[d]['git_checkout']['repo_url'] == repo_url:
          if d != '.':
            project_dir = checkout.root_dir.join(d)
          break

      with api.context(cwd=project_dir):
        commit_msg = api.git.get_commit_message(name='get commit msg')
      multipliers = api.jsonutil.extract_from_text(
          'extract',
          text=commit_msg,
          key=TEST_MULTIPLIER_KEY,
          default_contents=[])
      multipliers_path = api.path.mkstemp()
      api.file.write_json('write', multipliers_path, multipliers, indent=2)

  # Run the testsharder to collect test specifications and shard them.
  # Always create shards regardless test_in_shards in true or not.
  shards = api.testsharder.execute(
      'create test shards',
      testsharder_path=build.tool('testsharder'),
      build_dir=build.fuchsia_build_dir,
      max_shard_size=spec.test.max_shard_size,
      multipliers=multipliers_path,
      tags=spec.build.environment_tags,
  )

  build_artifacts = build.get_artifacts(shards)
  if spec.build.run_tests:
    build_artifact_hash = build_artifacts.isolate(api)
    step_result = api.step('logging build_artifact_hash', cmd=None)
    step_result.presentation.properties[
        BUILD_ARTIFACT_HASH_PROPERTY] = build_artifact_hash

  # If run_tests is true, then tests are included in the image, and we only care
  # about the size of the production image without tests.
  if build_artifacts.build_type == 'release' and not spec.build.run_tests:
    build.check_filesystem_sizes()


def GenTests(api):

  def spec_data(use_snapshot=False,
                build_type='debug',
                ninja_targets=(),
                sdk_subbuild=False,
                variants=(),
                device_type='QEMU',
                run_tests=True,
                test_in_shards=True,
                requires_secrets=False,
                gcs_bucket=None,
                debug_symbol_bucket='debug-symbols'):
    test_spec = None
    if run_tests:
      test_spec = Fuchsia.Test(
          device_type=device_type,
          max_shard_size=0,
          timeout_secs=30 * 60,
          pool='fuchsia.tests',
          test_in_shards=test_in_shards,
          requires_secrets=requires_secrets,
          swarming_expiration_timeout_secs=10 * 60,
          swarming_io_timeout_secs=5 * 60,
      )

    spec = Fuchsia(
        checkout=Fuchsia.Checkout(
            manifest='minimal',
            project='integration',
            remote='https://fuchsia.googlesource.com/manifest',
            use_snapshot=use_snapshot,
        ),
        build=Fuchsia.Build(
            variants=variants,
            build_type=build_type,
            run_tests=run_tests,
            ninja_targets=ninja_targets,
            sdk_subbuild=sdk_subbuild,
            board='boards/x64.gni',
            product='products/core.gni',
            target='x64',
            include_symbol_archive=False,
            include_breakpad_symbols=False,
            debug_symbol_bucket=debug_symbol_bucket,
            artifact_gcs_bucket='fuchsia-infra-artifacts',
        ),
        test=test_spec,
        gcs_bucket=gcs_bucket,
    )

    return api.properties(spec_msg=json_format.MessageToJson(spec))

  #yapf: disable
  yield (
    api.checkout.test('default', tryjob=False) +
    api.build.test('default') +
    spec_data(gcs_bucket='fuchsia-infra', run_tests=True)
  )

  yield (
    api.checkout.test('default_cq', tryjob=True) +
    api.build.test('default_cq', tryjob=True) +
    spec_data(run_tests=True) +
    api.buildbucket.try_build(
      # Values chosen to match the test data in jiri/test_api.py
      # example_source_manifest() so that we trigger the test multipliers
      # code path.
      project='manifest',
      git_repo='https://fuchsia.googlesource.com/manifest')
  )

  yield (
    api.checkout.test('build_type_release_not_run_tests', tryjob=False) +
    api.build.test('default') +
    spec_data(build_type='release', gcs_bucket='fuchsia-infra', run_tests=False)
  )
  # yapf: enable

  yield (api.checkout.test('sdk', tryjob=False) +
         api.build.test('sdk', tryjob=False) + spec_data(
             run_tests=False,
             ninja_targets=[
                 'sdk/archive/core.tar.gz', 'sdk/archive/fuchsia_dart.tar.gz'
             ],
             sdk_subbuild=True) + api.properties(parent_id='sdk-id'))
