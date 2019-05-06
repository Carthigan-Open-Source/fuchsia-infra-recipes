# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia and running tests."""

import os
import re

from google.protobuf import text_format as textpb
from recipe_engine.config import Enum, List, Set, Single
from recipe_engine.recipe_api import Property

from PB.recipe_modules.infra.fuchsia.fuchsia import Fuchsia

TARGETS = ['arm64', 'x64']

BUILD_TYPES = ['debug', 'release', 'thinlto', 'lto']

# TODO(IN-1102): Temporary measure to make migrating to specs easier.
DEFAULT_SPEC_DIR = 'infra/config/generated'

#TODO Make this constant importable for fuchsia.py and fuchsia_new.py
BUILD_ARTIFACT_HASH_PROPERTY = 'build_artifact_hash'

DEPS = [
    'infra/build',
    'infra/checkout',
    'infra/experimental',
    'infra/fuchsia',
    'infra/git',
    'infra/gitiles',
    'infra/gsutil',
    'infra/hash',
    'infra/jiri',
    'infra/release',
    'infra/tar',
    'infra/testsharder',
    'infra/testing',
    'infra/textproto',
    'recipe_engine/buildbucket',
    'recipe_engine/cipd',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/isolated',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/platform',
    'recipe_engine/properties',
    'recipe_engine/python',
    'recipe_engine/raw_io',
    'recipe_engine/step',
    'recipe_engine/swarming',
    'recipe_engine/url',
]

PROPERTIES = {
    # -----------------------CHECKOUT-related properties------------------------
    # NOTE: These properties are ignored if checkout_snapshot is True.
    'project':
        Property(kind=str, help='Jiri remote manifest project', default=None),
    'manifest':
        Property(kind=str, help='Jiri manifest to use', default=None),
    'remote':
        Property(kind=str, help='Remote manifest repository', default=None),
    'checkout_snapshot':
        Property(
            kind=bool,
            help='Whether or not to checkout from a Jiri snapshot.'
            ' Snapshot is expected to be found at revision in repository.',
            default=False),

    # --------------------------BUILD-related properties------------------------
    'target':
        Property(kind=Enum(*TARGETS), help='Target to build', default='arm64'),
    'build_type':
        Property(
            kind=Enum(*BUILD_TYPES), help='The build type', default='debug'),
    'packages':
        Property(kind=List(basestring), help='Packages to build', default=[]),
    'universe_packages':
        Property(
            kind=List(basestring),
            help='Packages to build and add to the universe set',
            default=[]),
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
            kind=Set(basestring),
            help='A set of extra target args to pass to ninja',
            default=[]),
    'board':
        Property(kind=str, help='Board to build', default=None),
    'product':
        Property(kind=str, help='Product to build', default=None),
    'include_breakpad_symbols':
        Property(
            kind=bool,
            help='Whether to build and upload breakpad_symbols',
            default=False),
    'exclude_images':
        Property(
            kind=bool,
            help='Whether to not build images',
            default=False),
    'include_symbol_archive':
        Property(
            kind=bool,
            help=
            'Whether to build and upload a tar archive of all symbolized binaries',
            default=False),

    # ---------------------------TEST-related properties------------------------
    'test_in_shards':
        Property(
            kind=bool, help='Whether to run tests as shards', default=False),
    'run_tests':
        Property(kind=bool, help='Whether to run target tests', default=False),
    'runtests_args':
        Property(
            kind=str,
            help='Shell-quoted string to add to the runtests commandline',
            default=''),
    'test_pool':
        Property(
            kind=str,
            help='Swarming pool from which a test task will be drawn',
            default='fuchsia.tests'),
    'environment_tags':
        Property(
            kind=List(str),
            help='Tags of environments on which the testsharder will key',
            default=[]),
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
    'requires_secrets':
        Property(
            kind=bool,
            help='Whether any plaintext needs to be supplied to the tests',
            default=False),

    # ---------------------------UPLOAD-related properties----------------------
    'gcs_bucket':
        Property(
            kind=str,
            help='GCS bucket for uploading checkout, build, and test results',
            default=''),
    # --------------------------------------------------------------------------
    # TODO(IN-1102): Defaults to infra/config/generated/$bucket/$buildername.
    # There are over 200+ builders that run the fuchsia recipe, and this is just
    # a temporary measure to ease migration to spec files before manually
    # updating all of those builder configs.
    'spec_path':
        Property(
            kind=str,
            help='Path to the spec file relative to the root of the project being validated',
            default=''),
}

def RunSteps(api, project, manifest, remote, checkout_snapshot, target,
             build_type, packages, universe_packages, variants, gn_args,
             ninja_targets, board, product, exclude_images,
             include_breakpad_symbols, include_symbol_archive, test_in_shards,
             run_tests, runtests_args, test_pool, environment_tags, device_type,
             pave, test_timeout_secs, requires_secrets, gcs_bucket, spec_path):
  def SynthesizeProto():
        return Fuchsia(
            gcs_bucket=gcs_bucket,
            checkout = Fuchsia.Checkout(
                attributes=api.properties.get('checkout.attributes'),
                manifest=api.properties.get('checkout.manifest') or manifest,
                project=api.properties.get('checkout.project') or project,
                remote=api.properties.get('checkout.remote') or remote,
                use_snapshot=api.properties.get('checkout.use_snapshot') or checkout_snapshot,
            ),
            # TODO(IN-1102): clang_toolchain
            build = Fuchsia.Build(
                board=api.properties.get('build.board') or board,
                build_type=api.properties.get('build.build_type') or build_type,
                debug_symbol_bucket=api.properties.get('build.debug_symbol_bucket'),
                environment_tags=api.properties.get('build.environment_tags') or environment_tags,
                exclude_images=api.properties.get('build.exclude_images') or exclude_images,
                gn_args=api.properties.get('build.gn_args') or gn_args,
                include_breakpad_symbols=api.properties.get('build.include_breakpad_symbols') or include_breakpad_symbols,
                include_symbol_archive=api.properties.get('build.include_symbol_archive') or include_symbol_archive,
                ninja_targets=api.properties.get('build.ninja_targets') or ninja_targets,
                packages=api.properties.get('build.packages') or packages,
                product=api.properties.get('build.product') or product,
                run_tests=api.properties.get('build.run_tests') or run_tests,
                target=api.properties.get('build.target') or target,
                universe_packages=api.properties.get('build.universe_packages') or universe_packages,
                variants=api.properties.get('build.variants') or variants,
            ),
            test = Fuchsia.Test(
                swarming_expiration_timeout_secs=api.properties.get('test.swarming_expiration_timeout_secs'),
                swarming_io_timeout_secs=api.properties.get('test.swarming_io_timeout_secs'),
                test_in_shards=api.properties.get('test.test_in_shards') or test_in_shards,
                runtests_args=api.properties.get('test.runtests_args') or runtests_args,
                pool=api.properties.get('test.pool') or test_pool,
                device_type=api.properties.get('test.device_type') or device_type,
                pave=api.properties.get('test.pave') or pave,
                timeout_secs=api.properties.get('test.timeout_secs') or test_timeout_secs,
                requires_secrets=api.properties.get('test.requires_secrets') or requires_secrets,
            )
        )

  # Attempt to load the proto API from the given spec_file. If the file was
  # specified but not found, temporarily treat this as a warning to support a
  # soft-transition away from properties, and synthesize it from the input
  # properties. If the file fails to parse, treat this as a failure.
  bb_build = api.buildbucket.build
  with api.step.nest('load spec') as bootstrap_step:
    if not spec_path:
        spec_path = '{dir}/{bucket}/{builder}'.format(
            dir=DEFAULT_SPEC_DIR,
            bucket=bb_build.builder.bucket,
            builder=bb_build.builder.builder,
        )
    try:
        bootstrap_step.presentation.step_text = "loading textproto " + spec_path
        spec = api.textproto.load_from_gitiles(spec_path, Fuchsia)
    except api.url.HTTPError as e:
        message = spec_path + " not found. synthesizing instead"
        bootstrap_step.presentation.status = api.step.WARNING
        bootstrap_step.presentation.step_text = message
        spec = SynthesizeProto()
    except api.textproto.ParseError as e:
        raise api.step.StepFailure("failed to parse %s: %s" % (spec_path, str(e)))

    # Log the textproto to logdog so we can programmatically scrape spec files
    # to check into the tree.
    bootstrap_step.presentation.logs['textproto'] = textpb.MessageToString(spec).split('\n')

  tryjob = api.properties.get('tryjob')
  upload_results = not tryjob and spec.gcs_bucket

  # Handle illegal settings around secrets.
  if spec.test.requires_secrets:
    if tryjob or spec.test.device_type != 'QEMU':
      raise api.step.InfraFailure(
          'the secrets pipeline is only supported in CI and on QEMU')

  bb_input = bb_build.input
  if spec.checkout.use_snapshot:
    if api.properties.get('tryjob'):
      assert len(bb_input.gerrit_changes) == 1
      checkout = api.checkout.from_patchset_snapshot(
          path=api.path['start_dir'],
          gerrit_change=bb_input.gerrit_changes[0])
    else:
      checkout = api.checkout.from_commit_snapshot(
          path=api.path['start_dir'],
          gitiles_commit=bb_input.gitiles_commit)

  else:
    assert spec.checkout.manifest
    assert spec.checkout.remote
    checkout = api.checkout.fuchsia_with_options(
        path=api.path['start_dir'],
        build=bb_build,
        manifest=spec.checkout.manifest,
        remote=spec.checkout.remote,
        project=spec.checkout.project,
    )

  if upload_results:
    checkout.upload_results(spec.gcs_bucket)

  # We can only derive repo from buildbucket when triggered in CI or CQ;
  # validate the checkout then.
  # Moreover, skip validation if checking out a snapshot, as that may have been
  # triggered by a project not corresponding to a repo in the checkout.
  triggered_by_ci_cq = (
      len(bb_input.gerrit_changes) > 0 or bb_input.gitiles_commit.project
  )
  if triggered_by_ci_cq and not spec.checkout.use_snapshot:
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
  archives_to_build = []
  # If we are not building images, then we need not build package-related
  # targets.
  if not spec.build.exclude_images:
    archives_to_build.extend(['archive', 'package-archive'])
  if spec.build.include_breakpad_symbols:
    archives_to_build.append('breakpad-symbol-archive')
  if spec.build.include_symbol_archive:
    archives_to_build.append('symbol-archive')

  build_dir = api.path['start_dir'].join('out')

  build = api.build.with_options(
      build_dir=build_dir,
      checkout=checkout,
      target=str(spec.build.target),
      build_type=str(spec.build.build_type),
      packages=spec.build.packages,
      universe_packages=spec.build.universe_packages,
      variants=spec.build.variants,
      gn_args=spec.build.gn_args,
      ninja_targets=list(spec.build.ninja_targets),
      board=spec.build.board,
      product=spec.build.product,
      collect_build_metrics=collect_build_metrics,
      build_images=not spec.build.exclude_images,
      archives_to_build=tuple(archives_to_build),
      gcs_bucket=spec.gcs_bucket,
  )

  if upload_results:
    build.upload_results(gcs_bucket=spec.gcs_bucket)

  shards = None

  if spec.test.test_in_shards:
    # Run the testsharder to collect test specifications and shard them.
    shards = api.testsharder.execute(
        'create test shards',
        build_dir=build.fuchsia_build_dir,
        tags=spec.build.environment_tags,
    )

  build_artifacts = build.get_artifacts(shards)

  # Run all the tests
  all_results = []

  if run_tests:
    test_timeout_secs = int(spec.test.timeout_secs)
    if spec.test.test_in_shards:
      all_results = api.testing.test_in_shards(
          pool=str(spec.test.pool),
          build_artifacts=build_artifacts,
          shards=build_artifacts.shards,
          timeout_secs=test_timeout_secs)
    else:
      all_results = [
          api.testing.deprecated_test(
              build_artifacts=build_artifacts,
              pool=str(spec.test.pool),
              timeout_secs=test_timeout_secs,
              pave=spec.test.pave,
              test_cmds=[
                  'runtests -o %s %s' % (
                      api.testing.results_dir_on_target,
                      str(spec.test.runtests_args),
                  ),
              ],
              device_type=str(spec.test.device_type),
              requires_secrets=spec.test.requires_secrets,
          )
      ]

  if upload_results:
    for test_results in all_results:
      test_results.upload_results(
          gcs_bucket=spec.gcs_bucket,
          process_coverage_data='profile' in build_artifacts.variants,
          llvm_profdata=build_artifacts.llvm_profdata,
          llvm_cov=build_artifacts.llvm_cov,
          ids_txt=build_artifacts.ids,
      )

  # Raise test failures
  with api.step.defer_results():
    for test_results in all_results:
      test_results.raise_failures()

  # If run_tests is true, then tests are included in the image, and we only care
  # about the size of the production image without tests.
  if build_artifacts.build_type == 'release' and not spec.build.run_tests:
    build.check_storage_sparse_size()


def GenTests(api):
  try_build = api.buildbucket.try_build_message(
      project="fuchsia",
      git_repo="https://fuchsia.googlesource.com/fuchsia",
  )
  ci_build = api.buildbucket.ci_build_message(
      project="fuchsia",
      git_repo="https://fuchsia.googlesource.com/fuchsia",
  )

  def git_ref_url_from_build_input(build_input):
    """Returns the URL to the root of the repo corresponding to the given build
       input.

    This should be part of the gitiles API, but then we have to make that API
    depend on buildbucket. Leave it here for now since it's just a workaround to
    ease the migration to spec files.

    Examples:
      Input: build input with a gerrit change for fuchsia.googlesource.com
      Output: "https://fuchsia.googlesource.com/+/refs/changes/33/112233"

      Input: build input with gitiles commit to fuchsia.googlesource.com
      Output: "https://fuchsia.googlesource.com/deadbeef"
    """
    if build_input.gerrit_changes:
      change = build_input.gerrit_changes[0]
      host = change.host.replace('-review.googlesource.com', '.googlesource.com')
      git_repo = 'https://{}/{}'.format(host, change.project)
      changeno = str(change.change)
      patchset = change.patchset
      ref = 'refs/changes/{}/{}/{}'.format(changeno[-2:], changeno, patchset)
    else:
      commit = build_input.gitiles_commit
      git_repo = 'https://{}/{}'.format(commit.host, commit.project)
      ref = commit.id
    return '{}/+/{}'.format(git_repo, ref)

  def spec_404_step_data(build):
    ref_url = git_ref_url_from_build_input(build.input)
    url = '{repo}/infra/config/generated/{bucket}/{builder}'.format(
        repo=ref_url,
        bucket=build.builder.bucket,
        builder=build.builder.builder,
    )
    return api.url.error(
      step_name='load spec.fetch {}?format=TEXT'.format(url),
      status_code=404,
    )

  # Tests using an input spec file.
  #
  # Successful test. This is intentionally minimal just to get something working.
  yield (
    api.fuchsia.test(
      'with_spec_file',
      properties=dict(spec_path='spec.cfg'),
    ) +
    api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/fuchsia',
      change_number=123456,
      patch_set=7,
    ) +
    api.gitiles.fetch(
      step_name='load spec.fetch https://fuchsia.googlesource.com/fuchsia/+/refs/changes/56/123456/7/spec.cfg?format=TEXT',
      data=textpb.MessageToString(Fuchsia(
          checkout = Fuchsia.Checkout(
              manifest = 'manifest',
              remote = 'remote',
          ),
          build = Fuchsia.Build(
              build_type = 'release',
              target = 'x64',
          )
      )),
    )
  )

  # 404. Should not result in a failure.
  yield (
    api.fuchsia.test(
      'with_spec_file_404',
      properties=dict(spec_path='spec.cfg'),
    ) +
    api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/fuchsia',
      change_number=123456,
      patch_set=7,
    ) +
    api.url.error(
      step_name='load spec.fetch https://fuchsia.googlesource.com/fuchsia/+/refs/changes/56/123456/7/spec.cfg?format=TEXT',
      status_code=404,
    )
  )

  # ParseError. Should result in a failure.
  yield (
    api.fuchsia.test(
      'with_malformed_spec_file',
      properties=dict(spec_path='spec.cfg'),
    ) +
    api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/fuchsia',
      change_number=123456,
      patch_set=7,
    ) +
    api.gitiles.fetch(
      step_name='load spec.fetch https://fuchsia.googlesource.com/fuchsia/+/refs/changes/56/123456/7/spec.cfg?format=TEXT',
      data="this is not a textproto",
    )
  )

  # Tests using the defaults provided by fuchsia.test().
  yield api.fuchsia.test(
      'default',
      properties={},
      bb_build=ci_build,
      steps=[spec_404_step_data(ci_build)],
  )
  yield api.fuchsia.test(
      'cq',
      tryjob=True,
      properties={},
      bb_build=try_build,
      steps=[spec_404_step_data(try_build)],
  )

  # Test cases for running tests.
  yield api.fuchsia.test(
      'isolated_tests',
      properties=dict(run_tests=True),
      bb_build=ci_build,
      steps=[spec_404_step_data(ci_build)],
  )

  yield api.fuchsia.test(
      'device_tests',
      properties=dict(
          run_tests=True,
          device_type='Intel NUC Kit NUC7i5DNHE',
      ),
      bb_build=ci_build,
      steps=[spec_404_step_data(ci_build)],
  )

  # Test cases for checking out Fuchsia from a snapshot.
  yield api.fuchsia.test(
      'checkout_from_snapshot',
      clear_default_properties=True,
      properties=dict(
          checkout_snapshot=True,
          repository='https://fuchsia.googlesource.com/snapshots',
          revision='69acf9677ff075e15329cc860d968c1f70be5e6a',
          target='x64',
          packages=['//topaz/packages:default'],
      ),
      bb_build=ci_build,
      steps=[spec_404_step_data(ci_build)],
  )

  yield api.fuchsia.test(
      'cq_checkout_from_snapshot',
      clear_default_properties=True,
      tryjob=True,
      properties=dict(
          checkout_snapshot=True,
          target='x64',
          packages=['//topaz/packages:default'],
      ),
      bb_build=try_build,
      steps=[spec_404_step_data(try_build)],
  )

  # Test passing universe packages.
  yield api.fuchsia.test(
      'with_universe_packages',
      properties=dict(
          target='x64',
          universe_packages=['//topaz/packages:universe'],
      ),
      bb_build=ci_build,
      steps=[spec_404_step_data(ci_build)],
  )

  # Test cases for generating symbol files as part of the build
  yield api.fuchsia.test(
      'include_breakpad_symbols',
      properties=dict(
          # build_type and target determine the path used in the key of
          # fuchsia.breakpad_symbol_summary below.
          build_type='release',
          target='x64',
          ninja_targets=['build/gn:breakpad_symbols'],
          include_breakpad_symbols=True,
      ),
      bb_build=ci_build,
      steps=[spec_404_step_data(ci_build)],
  )

  yield api.fuchsia.test(
      'include_symbol_archive',
      properties=dict(
          build_type='release',
          target='x64',
          include_symbol_archive=True,
      ),
      bb_build=ci_build,
      steps=[spec_404_step_data(ci_build)],
  )

  # Test cases for exercising the secrets pipeline.
  yield api.fuchsia.test(
      'ci_requires_secrets',
      tryjob=False,
      properties=dict(
          requires_secrets=True,
          run_tests=True,
          device_type='QEMU',
      ),
      bb_build=ci_build,
      steps=[spec_404_step_data(ci_build)],
  )

  yield api.fuchsia.test(
      'cq_requires_secrets',
      tryjob=True,
      # Secrets are not supported for tryjobs.
      expect_failure=True,
      clear_default_steps=True,
      properties=dict(
          requires_secrets=True,
          run_tests=True,
          device_type='QEMU',
      ),
      bb_build=try_build,
      steps=[spec_404_step_data(try_build)],
  )

  yield api.fuchsia.test(
      'ci_requires_secrets_on_hardware',
      tryjob=False,
      # Secrets are not supported on hardware.
      expect_failure=True,
      clear_default_steps=True,
      properties=dict(
          requires_secrets=True,
          run_tests=True,
          device_type='Intel NUC Kit NUC7i5DNHE',
      ),
      bb_build=ci_build,
      steps=[spec_404_step_data(ci_build)],
  )

  # Test cases for testing in shards.
  # TODO(IN-984): during mass clean-up, move this into into api.testing.test_api.
  testrunner_outputs = [
      'out.tar',
      'testrunner-stdout.txt',
      'testrunner-stderr.txt',
  ]
  yield api.fuchsia.test(
      'test_in_shards',
      clear_default_steps=True,
      properties=dict(
          run_tests=True,
          test_in_shards=True,
      ),
      bb_build=ci_build,
      steps=[
          spec_404_step_data(ci_build),
          api.fuchsia.shards_step_data(
              shards=[
                  api.testsharder.shard(
                      name='QEMU',
                      tests=[
                          api.testsharder.test(
                              name='test0',
                              path='/path/to/test0',
                              os='fuchsia',
                          )
                      ],
                      dimensions=dict(device_type='QEMU'),
                  ),
                  api.testsharder.shard(
                      name='NUC',
                      tests=[
                          api.testsharder.test(
                              name='test1',
                              path='/path/to/test1',
                              os='linux',
                          )
                      ],
                      dimensions=dict(device_type='NUC'),
                  ),
              ],
              load_back=False),
          api.testing.tasks_step_data(
              api.swarming.task_result(
                  id='610',
                  name='QEMU',
                  outputs=testrunner_outputs,
              ),
              api.swarming.task_result(
                  id='710',
                  name='NUC',
                  outputs=testrunner_outputs,
              ),
          ),
          api.fuchsia.test_step_data(shard_name='QEMU'),
          api.fuchsia.test_step_data(shard_name='NUC'),
      ])
