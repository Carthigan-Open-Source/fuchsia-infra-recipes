# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia SDKs."""

from contextlib import contextmanager
from copy import deepcopy

from recipe_engine.config import Enum
from recipe_engine.recipe_api import Property

import collections
import json

DEPS = [
    'infra/bazel',
    'infra/fuchsia',
    'infra/go',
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
    'recipe_engine/time',
]

BUILD_TYPE = 'release'

TARGETS = ['arm64', 'x64']

ISOLATED_OUTPUT_KEY = 'isolated_output_hash'

PROPERTIES = {
    'project':
        Property(kind=str, help='Jiri remote manifest project', default=''),
    'manifest':
        Property(kind=str, help='Jiri manifest to use', default=''),
    'remote':
        Property(kind=str, help='Remote manifest repository', default=''),
    'worker':
        Property(kind=bool, help='Whether this job is running as a worker', default=False),
    'sdk_id':
        Property(kind=str, help='SDK version id', default=''),
    'include_images':
        Property(kind=dict, help='', default={})
}

def ExtractBuilderBuildId(api, buildbucket_json):
    return_dict = {}
    builder = json.loads(buildbucket_json['build']['parameters_json'])['builder_name']
    build_id = buildbucket_json['build']['id']
    return_dict[builder] = build_id
    return return_dict


def WaitForBuilds(api, build_ids):
    waiting = True
    pending_build_ids = deepcopy(build_ids)
    buildbucket_running_status = ['STATUS_UNSPECIFIED', 'SCHEDULED', 'STARTED']
    with api.step.nest('Waiting for builds...'):
        while waiting:
            api.time.sleep(30)
            for build_id in pending_build_ids:
                status = api.buildbucket.get_build(build_id).stdout['build']['status']
                if status not in buildbucket_running_status:
                    api.step('Removing %s; Status %s' % (build_id, status), [])
                    pending_build_ids.remove(build_id)
            if not pending_build_ids:
                return


def GetSubBuildOutput(api, subbuild_dict):
    with api.step.nest('Getting sub-build artifacts...'):
        for builder, build_id in subbuild_dict.iteritems():
            build_result = api.buildbucket.get_build(build_id).stdout['build']
            if CheckBuildBucketSuccess(api, build_result):
                build_properties = json.loads(build_result['result_details_json'])['properties']
                isolated_output = build_properties[ISOLATED_OUTPUT_KEY]
                output_path = api.path['start_dir'].join('archives', builder)
                api.file.ensure_directory('ensure output directory', dest=output_path)
                api.isolated.download(
                    step_name='download %s archive' % builder,
                    isolated_hash=isolated_output,
                    output_dir=output_path)
            else:
                raise api.step.StepFailure('Sub-build %s failed!' % builder)


def CheckBuildBucketSuccess(api, build_result):
    if build_result['status'] in ('COMPLETED'):
        if build_result['result'] in ('SUCCESS'):
            return True
    return False


def RunSteps(api, project, manifest, remote, worker, include_images, sdk_id):
  build = api.buildbucket.build

  revision = build.input.gitiles_commit.id
  global_integration = 'global' in build.builder.bucket

  if worker:
    checkout = api.fuchsia.checkout(path=api.path['start_dir'], build=build, manifest=manifest, 
                                    remote=remote, project=project)

    build_output = api.fuchsia.build(
      checkout_root=checkout.root_dir,
      target=api.properties.get('target'),
      build_type='release',
      packages=['topaz/packages/sdk/topaz'],
      gn_args=['build_sdk_archives=true', 'sdk_id=%s' % sdk_id])

    sdk_archive_path = build_output.fuchsia_build_dir.join('sdk', 'archive', 'topaz.tar.gz')

    isolated = api.isolated.isolated(api.path.abs_to_path(api.path.dirname(sdk_archive_path)))

    isolated.add_file(path=sdk_archive_path)

    # Archive the isolated.
    sdk_archive_isolated_hash = isolated.archive('isolate artifacts')

    api.step.active_result.presentation.properties[ISOLATED_OUTPUT_KEY] = sdk_archive_isolated_hash

    return

  api.go.ensure_go()
  api.gsutil.ensure_gsutil()

  if include_images:
    image_defs = []

    for image_builder in include_images.values():
        image_defs.append({
        'bucket': 'luci.%s.%s' % (build.builder.project, build.builder.bucket),
        'parameters': {
            'builder_name': image_builder,
            # Force images to be built on Linux even if this is a Mac SDK build
            'swarming': {
                'override_builder_cfg': {
                    'dimensions': [
                        'os:Linux'
                    ]
                }
            }
        },
        'tags': api.buildbucket.tags_for_child_build
        })

    # Dispatch builds
    put_result = api.buildbucket.put(image_defs).stdout

    images_dict = {}
    for result in put_result['results']:
        images_dict.update(ExtractBuilderBuildId(api, result))

  # Create build definitions for each target.
  build_defs = []
  for target in TARGETS:
    build_defs.append({
       'bucket': 'luci.%s.%s' % (build.builder.project, build.builder.bucket),
       'parameters': {
           'builder_name': 'sdk-%s' % target,
           'properties': {
               'worker': True,
               'sdk_id': '%s' % build.id
           }
       },
       'tags': api.buildbucket.tags_for_child_build
    })

  # Dispatch builds
  put_result = api.buildbucket.put(build_defs).stdout

  subbuild_dict = {}
  for result in put_result['results']:
      subbuild_dict.update(ExtractBuilderBuildId(api, result))

  api.fuchsia.checkout(
    path=api.path['start_dir'],
    build=build,
    manifest=manifest,
    remote=remote,
    project=project)

  WaitForBuilds(api, subbuild_dict.values())

  GetSubBuildOutput(api, subbuild_dict)

  # Merge the SDK archives for each target into a single archive.
  # Note that "alpha" and "beta" below have no particular meaning.
  merge_path = api.path['start_dir'].join('scripts', 'sdk', 'merger',
                                          'merge.py')
  full_archive_path = api.path['cleanup'].join('merged_sdk_archive.tar.gz')
  api.python('merge sdk archives',
      merge_path,
      args=[
        '--alpha-archive',
        api.path['start_dir'].join('archives', 'sdk-x64', 'topaz.tar.gz'),
        '--beta-archive',
        api.path['start_dir'].join('archives', 'sdk-arm64', 'topaz.tar.gz'),
        '--output-archive',
        full_archive_path,
      ])

  # Generate a Bazel workspace along with its tests.
  # These tests are being run for every SDK type.
  scripts_path = api.path['start_dir'].join('scripts', 'sdk', 'bazel')
  sdk_dir = api.path['cleanup'].join('sdk-bazel')
  test_workspace_dir = api.path['cleanup'].join('tests')

  api.python('create bazel sdk',
      scripts_path.join('generate.py'),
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

    api.python('run tests',
        test_workspace_dir.join('run.py'),
        args=[
          '--bazel',
          bazel_path,
        ],
    )

  if include_images:
    WaitForBuilds(api, images_dict.values())

    for image, image_builder in include_images.iteritems():
        image_build_id = images_dict[image_builder]
        build_result = api.buildbucket.get_build(image_build_id).stdout['build']
        if CheckBuildBucketSuccess(api, build_result):
            build_properties = json.loads(build_result['result_details_json'])['properties']
            build_gcs_bucket = build_properties['gcs_bucket']
            api.gsutil.copy(
                src_bucket=build_gcs_bucket,
                src='builds/%s/build-archive.tgz' % image_build_id,
                dst_bucket='test-fuchsia-sdk',
                dst='%s/%s.tgz' % (build.id, image),
                link_name='gsutil.copy',
                unauthenticated_url=False)
        else:
            raise api.step.StepFailure('Image-build %s failed!' % image_builder)


  # Publish both the unprocessed SDK and the resulting Bazel SDK for Topaz.
  # TODO(nsylvain): Remove restriction on uploading only for global
  # integration CI once Bazel SDK consumers can differentiate between local
  # and global uploads.
  if revision and global_integration:
      gcs_archive_path = api.path.join('sdk', 'core',
                                      '%s-amd64' % api.platform.name)
      cipd_pkg_name = 'fuchsia/sdk/core/${platform}'
      upload_raw_sdk(
          api,
          sdk_name='raw-core-sdk',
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

def upload_raw_sdk(api, sdk_name, gcs_archive_path, cipd_pkg_name, archive_path,
                   remote, revision, upload_digest):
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
  if len(pins) > 0:
    api.step('Package is up-to-date', cmd=None)
    return

  pkg_def = api.cipd.PackageDefinition(
      package_name=cipd_pkg_name,
      package_root=staging_dir,
      install_mode='copy')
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
      }
  )

  gcs_bucket_path = 'sdk/%s/%s-amd64' % (sdk_name, api.platform.name)
  api.gsutil.upload(
      'fuchsia',
      cipd_pkg_file,
      api.gsutil.join(gcs_bucket_path, pin.instance_id),
      unauthenticated_url=True
  )


def UploadArchive(api, gcs_archive_path, cipd_pkg_name, sdk, out_dir, remote,
                  revision, upload_digest):
  digest = api.hash.sha1('hash archive', sdk)
  archive_bucket = 'fuchsia'
  api.gsutil.upload(
      bucket=archive_bucket,
      src=sdk,
      dst='%s/%s' % (gcs_archive_path, digest),
      link_name='archive',
      name='upload fuchsia-sdk %s' % digest,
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
      name='upload jiri.snapshot',
      unauthenticated_url=False)

  if upload_digest:
    # Record the digest of the most recently uploaded archive for downstream autorollers.
    digest_path = api.path['cleanup'].join('digest')
    api.file.write_text('write digest', digest_path, digest)
    api.gsutil.upload(
        bucket=archive_bucket,
        src=digest_path,
        dst='%s/LATEST_ARCHIVE' % gcs_archive_path,
        link_name='LATEST_ARCHIVE',
        name='upload latest digest',
        unauthenticated_url=False)

  # Upload the SDK to CIPD as well.
  pins = api.cipd.search(cipd_pkg_name, 'git_revision:' + revision)
  if len(pins) > 0:
    api.step('Package is up-to-date', cmd=None)
    return

  pkg_def = api.cipd.PackageDefinition(
      package_name=cipd_pkg_name,
      package_root=out_dir,
      install_mode='copy')
  pkg_def.add_dir(out_dir)

  api.cipd.create_from_pkg(
      pkg_def=pkg_def,
      refs=['latest'],
      tags={
        'git_revision': revision,
        'jiri_snapshot': digest,
      }
  )


# yapf: disable
def GenTests(api):
  buildbucket_responses = {
      'put': api.raw_io.output_text(json.dumps({'results':[{'build': {'parameters_json':'{\"builder_name\": \"###BUILDER_NAME###\"}', 'id':'###BUILD_ID###'}}]})),
      'get_started': api.raw_io.output_text(json.dumps({'build': {'status': 'STARTED'}})),
      'get_completed': api.raw_io.output_text(json.dumps({'build': {'status': 'COMPLETED'}})),
      'get_failure': api.raw_io.output_text(json.dumps({'build': {'status': 'COMPLETED', 'result': 'FAILURE'}})),
      'get_sub_build_result': api.raw_io.output_text(json.dumps({'build': {'status': 'COMPLETED', 'result': 'SUCCESS', 'result_details_json':'{\"properties\": {\"isolated_output_hash\": \"###BUILDER_NAME###\"}}'}})),
      'get_image_result': api.raw_io.output_text(json.dumps({'build': {'status': 'COMPLETED', 'result': 'SUCCESS', 'result_details_json':'{\"properties\": {\"gcs_bucket\": \"###BUCKET###\"}}'}})),
  }

  default_flow = (api.step_data('buildbucket.put', stdout=buildbucket_responses['put']) +
      api.step_data('buildbucket.put (2)', stdout=buildbucket_responses['put']) +
      api.step_data('Waiting for builds....buildbucket.get', stdout=buildbucket_responses['get_started']) +
      api.step_data('Waiting for builds....buildbucket.get (2)', stdout=buildbucket_responses['get_completed']) +
      api.step_data('Getting sub-build artifacts....buildbucket.get', stdout=buildbucket_responses['get_sub_build_result']) +
      api.step_data('Waiting for builds....buildbucket.get (3)', stdout=buildbucket_responses['get_completed']) +
      api.step_data('buildbucket.get', stdout=buildbucket_responses['get_image_result']))

  no_images_flow = (api.step_data('buildbucket.put', stdout=buildbucket_responses['put']) +
      api.step_data('Waiting for builds....buildbucket.get', stdout=buildbucket_responses['get_completed']) +
      api.step_data('Getting sub-build artifacts....buildbucket.get', stdout=buildbucket_responses['get_sub_build_result']))

  sub_build_failure_flow = (api.step_data('buildbucket.put', stdout=buildbucket_responses['put']) +
      api.step_data('Waiting for builds....buildbucket.get', stdout=buildbucket_responses['get_completed']) +
      api.step_data('Getting sub-build artifacts....buildbucket.get', stdout=buildbucket_responses['get_failure']))

  image_build_failure = (api.step_data('buildbucket.put', stdout=buildbucket_responses['put']) +
      api.step_data('buildbucket.put (2)', stdout=buildbucket_responses['put']) +
      api.step_data('Waiting for builds....buildbucket.get', stdout=buildbucket_responses['get_started']) +
      api.step_data('Waiting for builds....buildbucket.get (2)', stdout=buildbucket_responses['get_completed']) +
      api.step_data('Getting sub-build artifacts....buildbucket.get', stdout=buildbucket_responses['get_sub_build_result']) +
      api.step_data('Waiting for builds....buildbucket.get (3)', stdout=buildbucket_responses['get_completed']) +
      api.step_data('buildbucket.get', stdout=buildbucket_responses['get_failure']))

  revision = api.jiri.example_revision
  include_images = api.properties(include_images={'###IMAGE###': '###BUILDER_NAME###'})

  topaz_properties = api.properties(
      project='integration',
      manifest='fuchsia/topaz/topaz',
      remote='https://fuchsia.googlesource.com/integration',
  )

  topaz_local_ci = topaz_properties + api.buildbucket.ci_build(
    git_repo='https://fuchsia.googlesource.com/topaz',
    revision=revision,
  )
  topaz_global_ci = topaz_properties + api.buildbucket.ci_build(
    git_repo='https://fuchsia.googlesource.com/topaz',
    revision=revision,
    bucket='###global-integration-bucket###'
  )

  yield (api.test('worker') + api.properties(worker=True, sdk_id='###SDK_ID###', target='x64'))
  yield (api.test('local_ci') + topaz_local_ci + include_images + default_flow)
  yield (api.test('global_ci') + topaz_global_ci + include_images + default_flow)
  yield (api.test('global_ci_new_upload') +
      topaz_global_ci +
      include_images +
      default_flow +
      api.step_data('upload raw-core-sdk.cipd search fuchsia/sdk/core/${platform} ' +
                    'git_revision:%s' % revision,
                     api.json.output({'result': []})) +
      api.step_data('upload bazel sdk.cipd search fuchsia/sdk/bazel/${platform} ' +
                  'git_revision:%s' % revision,
                   api.json.output({'result': []}))

  )
  yield (api.test('cq') +
      api.buildbucket.try_build(
        git_repo='https://fuchsia.googlesource.com/topaz',
      ) +
      include_images +
      default_flow +
      topaz_properties
  )
  yield (api.test('no_images') + topaz_global_ci + no_images_flow)
  yield (api.test('sdk_build_failure') + topaz_global_ci + sub_build_failure_flow)
  yield (api.test('image_build_failure') + topaz_global_ci + include_images + image_build_failure)
# yapf: enable
