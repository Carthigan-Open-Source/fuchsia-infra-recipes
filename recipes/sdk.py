# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia SDKs."""

from contextlib import contextmanager
from recipe_engine.config import Enum
from recipe_engine.recipe_api import Property

import collections
import json

DEPS = [
    'infra/bazel',
    'infra/checkout',
    'infra/fuchsia',
    'infra/gsutil',
    'infra/hash',
    'infra/jiri',
    'infra/tar',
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
    'recipe_engine/time',
]

BUILD_TYPE = 'release'

# These represent the location of the isolated hash in the output of the
# sdk subbuild.  They need to be kept in sync with sdk_subbuild.py
ISOLATE_STEP_NAME = 'isolate artifacts'
ISOLATED_OUTPUT_KEY = 'isolated_output_hash'

TARGETS = ['arm64', 'x64']

PROPERTIES = {
    'project':
        Property(kind=str, help='Jiri remote manifest project'),
    'manifest':
        Property(kind=str, help='Jiri manifest to use'),
    'remote':
        Property(kind=str, help='Remote manifest repository'),
    'checkout_snapshot':
        Property(
            kind=bool,
            help='Whether or not to checkout from a Jiri snapshot.'
            ' Snapshot is expected to be found at the location specified by'
            ' BuildBucket input.',
            default=False),
    'gcs_bucket':
        Property(
            kind=str,
            help='GCS bucket for uploading the sdk.',
            default='fuchsia'),
    'sdk_name':
        Property(
            kind=str,
            help='The name of the sdk to build.',
            default='core',
        ),
    'cipd_root':
        Property(
            kind=str,
            help='The CIPD package root for upload.',
            default='fuchsia'),
    'include_images':
        Property(
            kind=dict,
            help='The Fuchsia Images to build alond with the sdk.',
            default={}),
    'publish':
        Property(
            kind=bool,
            help='Whether the built sdk is published.',
            default=False)
}

GCS_PATH_TEMPLATE = 'sdk/%s/%s-amd64'
CIPD_PKG_NAME_TEMPLATE = '%s/sdk/%s/${platform}'

BuildInfo = collections.namedtuple('BuildInfo', [
    'builder_name', 'buildbucket_id', 'swarming_task_id', 'build_type',
    'results'
])


def BuildbucketJsonToBuildInfo(api, buildbucket_json, build_type):
  builds_info = []
  for result in buildbucket_json['results']:
    builder_name = json.loads(
        result['build']['parameters_json'])['builder_name']
    buildbucket_id = result['build']['id']
    # TODO(crbug.com/859231): Use `api.buildbucket.build` to retrieve this information
    swarming_task_ids = [
        tag.split(':')[1]
        for tag in result['build']['tags']
        if 'swarming_task_id' in tag
    ]
    assert len(swarming_task_ids) == 1
    builds_info.append(
        BuildInfo(builder_name, buildbucket_id, swarming_task_ids[0],
                  build_type, {}))
  return builds_info


def PopulateBuildInfoResults(api, builds, build_type):
  with api.step.nest('fetch %s build results' % build_type):
    swarming_outputs = api.swarming.collect(
        'collect',
        tasks=[
            build.swarming_task_id
            for build in FilterByBuildType(api, builds, build_type)
        ],
    )
    isolated_output_path = api.path['start_dir'].join('isolated')
    for swarming_output in swarming_outputs:
      swarming_output.analyze()
      task_id = swarming_output.id
      builder_name = [
          build for build in builds if build.swarming_task_id == task_id
      ][0].builder_name
      with api.step.nest(builder_name):
        assert swarming_output.isolated_outputs is not None, (
            'build-run-result.json must have been isolated',)
        output_dir = isolated_output_path.join(task_id)
        api.file.ensure_directory('makedirs', dest=output_dir)
        api.isolated.download(
            step_name='download task results',
            isolated_hash=swarming_output.isolated_outputs.hash,
            output_dir=output_dir)
        recipe_result = api.json.read(
            name='read task results',
            path=output_dir.join('build-run-result.json')).json.output
        for i, build in enumerate(builds):
          if build.swarming_task_id == task_id:
            builds[i] = build._replace(results=recipe_result)
  return builds


def FetchSdkArtifacts(api, builds):
  with api.step.nest('fetch sdk artifacts'):
    isolated_output_path = api.path['start_dir'].join('archives')
    for build in FilterByBuildType(api, builds, 'sdk'):
      with api.step.nest(build.builder_name):
        if build.results['annotations']['status'] == 'SUCCESS':
          isolated_output = PropertyFromStep(
              api=api,
              steps=build.results['annotations']['substep'],
              step_name=ISOLATE_STEP_NAME,
              property_name=ISOLATED_OUTPUT_KEY)
          isolated_output = isolated_output.strip('"')
          output_dir = isolated_output_path.join(build.builder_name)
          api.file.ensure_directory('makedirs', dest=output_dir)
          api.isolated.download(
              step_name='download %s archive' % build.builder_name,
              isolated_hash=isolated_output,
              output_dir=output_dir)
        else:
          # TODO(IN-887): Inline step failure into this build
          raise api.step.StepFailure('build %s failed' % build.builder_name)


def RelocateArtifacts(api, builds, include_images, sdk_id):

  def RelocateArtifact(api, src_bucket, src_path, dst_path):
    api.gsutil.copy(
        src_bucket=src_bucket,
        src=src_path,
        dst_bucket='fuchsia-sdk',
        dst=dst_path,
        link_name='gsutil.copy',
        unauthenticated_url=False)

  with api.step.nest('relocate sdk image(s)'):
    for build in FilterByBuildType(api, builds, 'images'):
      image_name = [
          image_name
          for image_name, image_builder in include_images.iteritems()
          if image_builder == build.builder_name
      ][0]
      with api.step.nest(image_name):
        if build.results['annotations']['status'] == 'SUCCESS':
          build_gcs_bucket = PropertyFromStep(
              api=api,
              steps=build.results['annotations']['substep'],
              step_name='setup_build',
              property_name='gcs_bucket').strip('"')
          # build-archive.tgz
          RelocateArtifact(
              api=api,
              src_bucket=build_gcs_bucket,
              src_path='builds/%s/build-archive.tgz' % build.buildbucket_id,
              dst_path='%s/images/%s.tgz' % (sdk_id, image_name),
          )
          # packages.tar.gz
          RelocateArtifact(
              api=api,
              src_bucket=build_gcs_bucket,
              src_path='builds/%s/packages.tar.gz' % build.buildbucket_id,
              dst_path='%s/packages/%s.tar.gz' % (sdk_id, image_name),
          )
        else:
          # TODO(IN-887): Inline step failure into this build
          raise api.step.StepFailure('build %s failed' % build.builder_name)


def FilterByBuildType(api, builds, build_type):
  return [build for build in builds if build.build_type == build_type]


def PropertyFromStep(api, steps, step_name, property_name):
  step_properties = [
      step['step']['property']
      for step in steps
      if step['step']['name'] == step_name
  ][0]
  return [
      step_property['value']
      for step_property in step_properties
      if step_property['name'] == property_name
  ][0]


def TriggerSubBuilds(api, step_name, build_defs, build_type):
  """Triggers builds of artifacts needed for the SDK.

  Args:
    api (recipe_api.RecipeApi): A recipe API.
    step_name (str): The name of the step.
    build_defs (dict): Build configurations for buildbucket; see the
      documentation of api.buildbucket.put() for more details.
    build_type (str): The type of artifacts being built.

  Returns:
    A list of BuildInfo objects corresponding to the triggered builds.
  """
  with api.step.nest(step_name) as trigger_step:
    builds = BuildbucketJsonToBuildInfo(
        api,
        api.buildbucket.put(build_defs).stdout,
        build_type,
    )
    for build in builds:
      trigger_step.presentation.links[build.builder_name] = (
          'https://ci.chromium.org/b/%s' % build.buildbucket_id)
    return builds


def RunSteps(api, project, manifest, remote, checkout_snapshot, gcs_bucket,
             sdk_name, cipd_root, include_images, publish):
  build = api.buildbucket.build

  revision = build.input.gitiles_commit.id

  builds = []

  bucket = 'luci.%s.%s' % (build.builder.project, build.builder.bucket)

  properties = {'sdk_id': '%s' % build.id}
  # TODO(crbug.com/859231): Remove properties after BuildBucketV2
  _PASSTHROUGH_PROPERTIES = [
      'patch_storage', 'patch_gerrit_url', 'patch_project', 'patch_issue',
      'patch_set', 'revision', 'tryjob'
  ]
  for prop in _PASSTHROUGH_PROPERTIES:
    if prop in api.properties:
      properties[prop] = api.properties[prop]

  # Create builds for SDK Fuchsia images
  if publish and include_images:
    image_build_defs = []

    for image_builder in include_images.values():
      image_build_defs.append({
          'bucket': bucket,
          'parameters': {
              'builder_name': image_builder,
              'properties': properties
          },
          'tags': api.buildbucket.tags_for_child_build
      })

    builds.extend(
        TriggerSubBuilds(api, 'create image build(s)', image_build_defs,
                         'images'))

  # Create build definitions for each target.
  sdk_build_defs = []
  builder_names = [
      'sdk-subbuild-%s-%s' % (target, api.platform.name) for target in TARGETS
  ]
  for builder_name in builder_names:
    sdk_build_defs.append({
        'bucket': bucket,
        'parameters': {
            'builder_name': builder_name,
            'properties': properties,
        },
        'tags': api.buildbucket.tags_for_child_build
    })

  builds.extend(
      TriggerSubBuilds(api, 'create sdk builds', sdk_build_defs, 'sdk'))

  if checkout_snapshot:
    if api.properties.get('tryjob'):
      assert len(build.input.gerrit_changes) == 1
      checkout = api.checkout.from_patchset_snapshot(
          path=api.path['start_dir'],
          gerrit_change=build.input.gerrit_changes[0])
    else:
      checkout = api.checkout.from_commit_snapshot(
          path=api.path['start_dir'], gitiles_commit=build.input.gitiles_commit)
  else:
    assert manifest
    assert remote
    checkout = api.checkout.deprecated_fuchsia_checkout(
        path=api.path['start_dir'],
        build=build,
        manifest=manifest,
        remote=remote,
        project=project,
    )

  # Wait for builds to complete, then populate their result metadata
  builds = PopulateBuildInfoResults(api, builds, 'sdk')

  # Download the individual SDK archives
  FetchSdkArtifacts(api, builds)

  # Merge the SDK archives for each target into a single archive.
  # Note that "alpha" and "beta" below have no particular meaning.
  merge_path = checkout.root_dir.join('scripts', 'sdk', 'merger', 'merge.py')
  full_archive_path = api.path['cleanup'].join('merged_sdk_archive.tar.gz')
  api.python(
      'merge sdk archives',
      merge_path,
      args=[
          '--alpha-archive',
          api.path['start_dir'].join('archives', builder_names[0],
                                     'topaz.tar.gz'),
          '--beta-archive',
          api.path['start_dir'].join('archives', builder_names[1],
                                     'topaz.tar.gz'),
          '--output-archive',
          full_archive_path,
      ])

  # Generate a Bazel workspace along with its tests.
  # These tests are being run for every SDK type.
  generate_bazel_path = api.path['start_dir'].join('scripts', 'sdk', 'bazel',
                                                   'generate.py')
  sdk_dir = api.path['cleanup'].join('sdk-bazel')
  test_workspace_dir = api.path['cleanup'].join('tests')

  api.python(
      'create bazel sdk',
      generate_bazel_path,
      args=[
          '--archive',
          full_archive_path,
          '--output',
          sdk_dir,
          '--tests',
          test_workspace_dir,
      ],
  )

  with api.step.nest('test sdk'):
    bazel_path = api.bazel.ensure_bazel()

    api.python(
        'run tests',
        test_workspace_dir.join('run.py'),
        args=[
            '--bazel',
            bazel_path,
        ],
    )

  # Publish both the unprocessed SDK and the resulting Bazel SDK for Topaz.
  if not publish:
    return

  api.gsutil.ensure_gsutil()
  if include_images:
    # Wait for builds to complete, then populate their result metadata.
    builds = PopulateBuildInfoResults(api, builds, 'images')

    # Relocate the image build outputs into a well-known location based on
    # sdk_id.
    RelocateArtifacts(api, builds, include_images, build.id)

  gcs_archive_path = GCS_PATH_TEMPLATE % (sdk_name, api.platform.name)
  cipd_pkg_name = CIPD_PKG_NAME_TEMPLATE % (cipd_root, sdk_name)

  UploadRawSdk(
      api,
      sdk_name='raw-core-sdk',
      gcs_archive_bucket=gcs_bucket,
      gcs_archive_path=gcs_archive_path,
      cipd_pkg_name=cipd_pkg_name,
      archive_path=full_archive_path,
      remote=remote,
      revision=revision,
      upload_digest=True,
  )

  with api.step.nest('upload bazel sdk'):
    # Upload the SDK to CIPD and GCS.
    UploadPackage(api, 'bazel', sdk_dir, remote, revision)


def UploadRawSdk(api, sdk_name, gcs_archive_bucket, gcs_archive_path,
                 cipd_pkg_name, archive_path, remote, revision, upload_digest):
  sdk_dir = api.path['cleanup'].join(sdk_name)

  # Extract the archive to a directory for CIPD processing.
  with api.step.nest('extract ' + sdk_name):
    api.file.ensure_directory('create sdk dir', sdk_dir)
    api.tar.ensure_tar()
    api.tar.extract(
        step_name='unpack sdk archive',
        path=archive_path,
        directory=sdk_dir,
    )

  if revision:
    with api.step.nest('upload ' + sdk_name):
      # Upload the raw SDK to GCS and CIPD. Only upload digest when
      # upload_digest is true.
      UploadArchive(
          api,
          gcs_archive_bucket=gcs_archive_bucket,
          gcs_archive_path=gcs_archive_path,
          cipd_pkg_name=cipd_pkg_name,
          sdk=archive_path,
          out_dir=sdk_dir,
          remote=remote,
          revision=revision,
          upload_digest=upload_digest,
      )


# Given an SDK |sdk_name| with artifacts found in |staging_dir|, upload a
# corresponding .cipd file to CIPD and GCS.
def UploadPackage(api, sdk_name, staging_dir, remote, revision):
  cipd_pkg_name = 'fuchsia/sdk/%s/${platform}' % sdk_name
  pins = api.cipd.search(cipd_pkg_name, 'git_revision:' + revision)
  if pins:
    api.step('Package is up-to-date', cmd=None)
    return

  pkg_def = api.cipd.PackageDefinition(
      package_name=cipd_pkg_name, package_root=staging_dir, install_mode='copy')
  pkg_def.add_dir(staging_dir)
  pkg_def.add_version_file('.versions/sdk.cipd_version')

  cipd_pkg_file = api.path['cleanup'].join('sdk.cipd')

  api.cipd.build_from_pkg(
      pkg_def=pkg_def,
      output_package=cipd_pkg_file,
  )
  pin = api.cipd.register(
      package_name=cipd_pkg_name,
      package_path=cipd_pkg_file,
      refs=['latest'],
      tags={
          'git_revision': revision,
      })

  gcs_bucket_path = 'sdk/%s/%s-amd64' % (sdk_name, api.platform.name)
  api.gsutil.upload(
      'fuchsia',
      cipd_pkg_file,
      api.gsutil.join(gcs_bucket_path, pin.instance_id),
      unauthenticated_url=True)


def UploadArchive(api, gcs_archive_bucket, gcs_archive_path, cipd_pkg_name, sdk,
                  out_dir, remote, revision, upload_digest):
  digest = api.hash.sha1('hash archive', sdk)
  api.gsutil.upload(
      bucket=gcs_archive_bucket,
      src=sdk,
      dst='%s/%s' % (gcs_archive_path, digest),
      link_name='archive',
      name='upload fuchsia-sdk %s' % digest,
      # Publicly available.
      unauthenticated_url=True)
  # Note that this will upload the snapshot to a location different from the
  # path that api.fuchsia copied it to. This uses a path based on the hash of
  # the SDK artifact, not based on the hash of the snapshot itself. Clients can
  # use this to find the snapshot used to build a specific SDK artifact.
  snapshot_file = api.path['cleanup'].join('jiri.snapshot')
  api.jiri.snapshot(snapshot_file)
  api.gsutil.upload(
      bucket='fuchsia-snapshots',
      src=snapshot_file,
      dst=digest,
      link_name='jiri.snapshot',
      name='upload jiri.snapshot')

  if upload_digest:
    # Record the digest of the most recently uploaded archive for downstream autorollers.
    digest_path = api.path['cleanup'].join('digest')
    api.file.write_text('write digest', digest_path, digest)
    api.gsutil.upload(
        bucket=gcs_archive_bucket,
        src=digest_path,
        dst='%s/LATEST_ARCHIVE' % gcs_archive_path,
        link_name='LATEST_ARCHIVE',
        name='upload latest digest')

  # Upload the SDK to CIPD as well.
  pins = api.cipd.search(cipd_pkg_name, 'git_revision:' + revision)
  if len(pins) > 0:
    api.step('Package is up-to-date', cmd=None)
    return

  pkg_def = api.cipd.PackageDefinition(
      package_name=cipd_pkg_name, package_root=out_dir, install_mode='copy')
  pkg_def.add_dir(out_dir)

  api.cipd.create_from_pkg(
      pkg_def=pkg_def,
      refs=['latest'],
      tags={
          'git_revision': revision,
          'jiri_snapshot': digest,
      })


def GenTests(api):

  recipe_failure = {'annotations': {'status': 'FAILURE'}}

  default_flow = (
      api.step_data(
          'create sdk builds.buildbucket.put',
          stdout=api.raw_io.output_text(
              json.dumps({
                  'results': [{
                      'build': {
                          'parameters_json':
                              '{\"builder_name\": \"###BUILDER_NAME###\"}',
                          'id':
                              '###BUILD_ID###',
                          'tags': ["swarming_task_id:###SWARMING_TASK_ID###"]
                      }
                  }]
              }))) + api.step_data(
                  'fetch sdk build results.collect',
                  api.swarming.collect(task_results=[
                      api.swarming.task_result(
                          id='###SWARMING_TASK_ID###',
                          name="sdk-build-results",
                      )
                  ])) +
      api.step_data(
          'fetch sdk build results.###BUILDER_NAME###.read task results',
          api.json.output({
              'annotations': {
                  'status':
                      'SUCCESS',
                  'substep': [{
                      'step': {
                          'name':
                              ISOLATE_STEP_NAME,
                          'property': [{
                              'name': ISOLATED_OUTPUT_KEY,
                              'value': '\"###ISOLATE_HASH###\"'
                          }]
                      }
                  }]
              }
          })))

  publish_flow = (
      api.properties(
          publish=True,
          include_images={'###SDK_IMAGE###': '###SDK_IMAGE_BUILDER###'}) +
      api.step_data(
          'create image build(s).buildbucket.put',
          stdout=api.raw_io.output_text(
              json.dumps({
                  'results': [{
                      'build': {
                          'parameters_json':
                              '{\"builder_name\": \"###SDK_IMAGE_BUILDER###\"}',
                          'id':
                              '###SDK_BUILD_ID###',
                          'tags':
                              ["swarming_task_id:###SDK_SWARMING_TASK_ID###"]
                      }
                  }]
              }))) + api.step_data(
                  'fetch images build results.collect',
                  api.swarming.collect(task_results=[
                      api.swarming.task_result(
                          id='###SDK_SWARMING_TASK_ID###',
                          name="sdk-build-results",
                      )
                  ])) +
      api.step_data(
          'fetch images build results.###SDK_IMAGE_BUILDER###.read task results',
          api.json.output({
              'annotations': {
                  'status':
                      'SUCCESS',
                  'substep': [{
                      'step': {
                          'name':
                              'setup_build',
                          'property': [{
                              'name': 'gcs_bucket',
                              'value': '\"###BUILD_GCS_BUCKET###\"'
                          }]
                      }
                  }]
              }
          })))

  sdk_build_failure = api.step_data(
      'fetch sdk build results.###BUILDER_NAME###.read task results',
      api.json.output(recipe_failure))

  sdk_image_build_failure = api.step_data(
      'fetch images build results.###SDK_IMAGE_BUILDER###.read task results',
      api.json.output(recipe_failure))

  revision = api.jiri.example_revision

  topaz_properties = api.properties(
      project='integration',
      manifest='fuchsia/topaz/topaz',
      remote='https://fuchsia.googlesource.com/integration',
  )

  topaz_local_ci = topaz_properties + api.buildbucket.ci_build(
      git_repo='https://fuchsia.googlesource.com/topaz',
      revision=revision,
  ) + api.properties(revision=revision)

  topaz_global_ci = topaz_properties + api.buildbucket.ci_build(
      git_repo='https://fuchsia.googlesource.com/topaz',
      revision=revision,
      bucket='###global-integration-bucket###') + api.properties(
          revision=revision)

  topaz_local_cq = topaz_properties + api.buildbucket.try_build(
  ) + api.properties(
      tryjob=True,
      patch_storage='###patch_storage###',
      patch_gerrit_url='###patch_gerrit_url###',
      patch_project='###patch_project###',
      patch_issue='###patch_issue###',
      patch_set='###patch_set###')

  yield (api.test('local_ci') + topaz_local_ci + default_flow)
  yield (api.test('local_cq') + topaz_local_cq + default_flow)
  yield (api.test('snapshot_ci') + topaz_local_ci + default_flow +
         api.properties(checkout_snapshot=True))
  yield (api.test('snapshot_cq') + topaz_local_cq + default_flow +
         api.properties(checkout_snapshot=True))
  yield (api.test('local_ci_mac') + topaz_local_ci + default_flow +
         api.platform.name('mac'))
  yield (api.test('global_ci') + topaz_global_ci + publish_flow + default_flow)
  yield (api.test('local_ci_build_failure') + topaz_global_ci + default_flow +
         sdk_build_failure)
  yield (api.test('global_ci_image_failure') + topaz_global_ci + publish_flow +
         default_flow + sdk_image_build_failure)
  yield (api.test('global_ci_new_upload') + topaz_global_ci + publish_flow +
         default_flow + api.step_data(
             'upload raw-core-sdk.cipd search fuchsia/sdk/core/${platform} ' +
             'git_revision:%s' % revision, api.json.output({
                 'result': []
             })) + api.step_data(
                 'upload bazel sdk.cipd search fuchsia/sdk/bazel/${platform} ' +
                 'git_revision:%s' % revision, api.json.output({
                     'result': []
                 })))
