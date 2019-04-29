# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia SDKs."""

from contextlib import contextmanager
from recipe_engine.config import Enum
from recipe_engine.recipe_api import Property

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2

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
    Property(kind=bool,
             help='Whether or not to checkout from a Jiri snapshot.'
             ' Snapshot is expected to be found at the location specified by'
             ' BuildBucket input.',
             default=False),
    'gcs_bucket':
    Property(kind=str,
             help='GCS bucket for uploading the sdk.',
             default='fuchsia'),
    'sdk_name':
    Property(
        kind=str,
        help='The name of the sdk to build.',
        default='core',
    ),
    'cipd_root':
    Property(kind=str,
             help='The CIPD package root for upload.',
             default='fuchsia'),
    'include_images':
    Property(kind=dict,
             help='The Fuchsia Images to build alond with the sdk.',
             default={}),
    'publish':
    Property(kind=bool,
             help='Whether the built sdk is published.',
             default=False),
    'sdk_id':
    Property(kind=str, help='SDK version id', default=None),
    'embedded_images':
    Property(kind=bool,
             help='Whether to build embedded SDK images separately; this is a '
             'transitional property while consumers migrate off embedded '
             'images.',
             default=False)
}

GCS_PATH_TEMPLATE = 'sdk/%s/%s-amd64'
CIPD_PKG_NAME_TEMPLATE = '%s/sdk/%s/${platform}'


def FetchSdkArtifacts(api, builds):
    with api.step.nest('fetch sdk artifacts'):
        isolated_output_path = api.path['start_dir'].join('archives')
        for build in builds.values():
            with api.step.nest(build.builder.builder):
                if build.status == common_pb2.SUCCESS:
                    isolated_output = build.output.properties[
                        ISOLATED_OUTPUT_KEY].strip('"')
                    output_dir = isolated_output_path.join(
                        build.builder.builder)
                    api.file.ensure_directory('makedirs', dest=output_dir)
                    api.isolated.download(step_name='download %s archive' %
                                          build.builder.builder,
                                          isolated_hash=isolated_output,
                                          output_dir=output_dir)
                else:
                    # TODO(IN-887): Inline step failure into this build
                    raise api.step.StepFailure('build %s failed' %
                                               build.builder.builder)


def RelocateArtifacts(api, builds, include_images, sdk_id):

    def RelocateArtifact(api, src_bucket, src_path, dst_path):
        api.gsutil.copy(src_bucket=src_bucket,
                        src=src_path,
                        dst_bucket='fuchsia-sdk',
                        dst=dst_path,
                        link_name='gsutil.copy',
                        unauthenticated_url=False)

    with api.step.nest('relocate sdk image(s)'):
        for build in builds.values():
            image_name = next(
                image_name
                for image_name, image_builder in include_images.iteritems()
                if image_builder == build.builder.builder)
            with api.step.nest(image_name):
                if build.status == common_pb2.SUCCESS:
                    build_gcs_bucket = build.output.properties[
                        'gcs_bucket'].strip('"')
                    # build-archive.tgz
                    RelocateArtifact(
                        api=api,
                        src_bucket=build_gcs_bucket,
                        src_path='builds/%s/build-archive.tgz' % build.id,
                        dst_path='%s/images/%s.tgz' % (sdk_id, image_name),
                    )
                    # packages.tar.gz
                    RelocateArtifact(
                        api=api,
                        src_bucket=build_gcs_bucket,
                        src_path='builds/%s/packages.tar.gz' % build.id,
                        dst_path='%s/packages/%s.tar.gz' % (sdk_id, image_name),
                    )
                else:
                    # TODO(IN-887): Inline step failure into this build
                    raise api.step.StepFailure('build %s failed' %
                                               build.builder.builder)


def RunSteps(api, project, manifest, remote, checkout_snapshot, gcs_bucket,
             sdk_name, cipd_root, include_images, publish, sdk_id,
             embedded_images):
    build = api.buildbucket.build

    revision = build.input.gitiles_commit.id

    image_builds = []
    sdk_builds = []

    if not sdk_id:
        sdk_id = str(build.id)
    properties = {'sdk_id': sdk_id}

    if publish and include_images:
        image_schedule_reqs = []

        for image_builder in include_images.values():
            image_schedule_reqs.append(
                api.buildbucket.schedule_request(builder=image_builder,
                                                 properties=properties))

        image_builds.extend(
            api.buildbucket.schedule(
                schedule_build_requests=image_schedule_reqs,
                step_name='schedule image builds'))

    sdk_schedule_reqs = []
    builder_names = [
        'sdk-%s-subbuild-%s-%s' % (sdk_name, target, api.platform.name)
        for target in TARGETS
    ]
    for builder_name in builder_names:
        sdk_schedule_reqs.append(
            api.buildbucket.schedule_request(builder=builder_name,
                                             properties=properties))

    if embedded_images:
        properties.update({
            'ninja_targets': ['sdk/archive/images.tar.gz'],
            'sdk_name': 'images',
        })
        embedded_image_builder_names = [
            'sdk-images-%s' % target for target in TARGETS
        ]
        for builder_name in embedded_image_builder_names:
            sdk_schedule_reqs.append(
                api.buildbucket.schedule_request(builder=builder_name,
                                                 properties=properties))
        builder_names.extend(embedded_image_builder_names)

    sdk_builds.extend(
        api.buildbucket.schedule(schedule_build_requests=sdk_schedule_reqs,
                                 step_name='schedule sdk builds'))

    if checkout_snapshot:
        if api.properties.get('tryjob'):
            assert len(build.input.gerrit_changes) == 1
            checkout = api.checkout.from_patchset_snapshot(
                path=api.path['start_dir'],
                gerrit_change=build.input.gerrit_changes[0])
        else:
            checkout = api.checkout.from_commit_snapshot(
                path=api.path['start_dir'],
                gitiles_commit=build.input.gitiles_commit)
    else:
        assert manifest
        assert remote
        checkout = api.checkout.fuchsia_with_options(
            path=api.path['start_dir'],
            build=build,
            manifest=manifest,
            remote=remote,
            project=project,
        )

    sdk_builds = api.buildbucket.collect_builds(
        build_ids=[sdk_build.id for sdk_build in sdk_builds],
        step_name='collect sdk build results')

    # Download the individual SDK archives
    FetchSdkArtifacts(api, sdk_builds)

    # Merge the SDK archives for each target into a single archive.
    merge_path = checkout.root_dir.join('scripts', 'sdk', 'merger', 'merge.py')
    full_archive_path = api.path['cleanup'].join('merged_sdk_archive.tar.gz')
    archive_name = sdk_name
    # The 'core' sdk still carries the 'topaz' target name in GN, we need to
    # finish the swap.
    if sdk_name == 'core':
        archive_name = 'topaz'
    api.python('merge sdk archives',
               merge_path,
               args=[
                   '--first-archive',
                   api.path['start_dir'].join('archives', builder_names[0],
                                              '%s.tar.gz' % archive_name),
                   '--second-archive',
                   api.path['start_dir'].join('archives', builder_names[1],
                                              '%s.tar.gz' % archive_name),
                   '--output-archive',
                   full_archive_path,
               ])

    if embedded_images:
        full_images_archive_path = api.path['cleanup'].join(
            'merged_images_archive.tar.gz')
        api.python('merge image archives',
                   merge_path,
                   args=[
                       '--first-archive',
                       api.path['start_dir'].join('archives', builder_names[2],
                                                  'images.tar.gz'),
                       '--second-archive',
                       api.path['start_dir'].join('archives', builder_names[3],
                                                  'images.tar.gz'),
                       '--output-archive',
                       full_images_archive_path,
                   ])
        api.python('merge sdk & image archives',
                   merge_path,
                   args=[
                       '--first-archive',
                       full_archive_path,
                       '--second-archive',
                       full_images_archive_path,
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

    # Publish the core SDK.
    if not publish:
        return

    api.gsutil.ensure_gsutil()
    if include_images:
        image_builds = api.buildbucket.collect_builds(
            build_ids=[image_build.id for image_build in image_builds],
            step_name='collect image build results')

        # Relocate the image build outputs into a well-known location based on
        # sdk_id.
        RelocateArtifacts(api, image_builds, include_images, build.id)

    gcs_archive_path = GCS_PATH_TEMPLATE % (sdk_name, api.platform.name)
    cipd_pkg_name = CIPD_PKG_NAME_TEMPLATE % (cipd_root, sdk_name)

    UploadRawSdk(api,
                 sdk_name='raw-core-sdk',
                 gcs_archive_bucket=gcs_bucket,
                 gcs_archive_path=gcs_archive_path,
                 cipd_pkg_name=cipd_pkg_name,
                 archive_path=full_archive_path,
                 remote=remote,
                 revision=revision,
                 update_latest=True,
                 sdk_id=sdk_id,
                 build_id=str(build.id))


def UploadRawSdk(api, sdk_name, gcs_archive_bucket, gcs_archive_path,
                 cipd_pkg_name, archive_path, remote, revision, update_latest,
                 sdk_id, build_id):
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
            # Upload the raw SDK to GCS and CIPD. Only upload sdk_id when
            # update_latest is true.
            UploadArchive(
                api,
                gcs_archive_bucket=gcs_archive_bucket,
                gcs_archive_path=gcs_archive_path,
                cipd_pkg_name=cipd_pkg_name,
                sdk=archive_path,
                out_dir=sdk_dir,
                remote=remote,
                revision=revision,
                update_latest=update_latest,
                sdk_id=sdk_id,
                build_id=build_id,
            )


def UploadArchive(api, gcs_archive_bucket, gcs_archive_path, cipd_pkg_name, sdk,
                  out_dir, remote, revision, update_latest, sdk_id, build_id):
    api.gsutil.upload(
        bucket=gcs_archive_bucket,
        src=sdk,
        dst='%s/%s' % (gcs_archive_path, sdk_id),
        link_name='archive',
        name='upload fuchsia-sdk %s' % sdk_id,
        # Publicly available.
        unauthenticated_url=True)
    # Only upload a snapshot if this build was invoked by the scheduler.  If the
    # sdk_id equals the build_id then the sdk_id was not passed as a property by
    # another recipe.
    if sdk_id == build_id:
        # Note that this will upload the snapshot to a location different from the
        # path that api.fuchsia copied it to. This uses a path based on the hash of
        # the SDK artifact, not based on the hash of the snapshot itself. Clients can
        # use this to find the snapshot used to build a specific SDK artifact.
        snapshot_file = api.path['cleanup'].join('jiri.snapshot')
        api.jiri.snapshot(snapshot_file)
        api.gsutil.upload(bucket='fuchsia-snapshots',
                          src=snapshot_file,
                          dst=sdk_id,
                          link_name='jiri.snapshot',
                          name='upload jiri.snapshot')

    if update_latest:
        # Record the sdk_id of the most recently uploaded archive for downstream autorollers.
        sdk_id_path = api.path['cleanup'].join('sdk_id')
        api.file.write_text('write sdk_id', sdk_id_path, sdk_id)
        api.gsutil.upload(bucket=gcs_archive_bucket,
                          src=sdk_id_path,
                          dst='%s/LATEST_ARCHIVE' % gcs_archive_path,
                          link_name='LATEST_ARCHIVE',
                          name='upload latest sdk_id')

    # Upload the SDK to CIPD as well.
    pins = api.cipd.search(cipd_pkg_name, 'git_revision:' + revision)
    if len(pins) > 0:
        api.step('Package is up-to-date', cmd=None)
        return

    pkg_def = api.cipd.PackageDefinition(package_name=cipd_pkg_name,
                                         package_root=out_dir,
                                         install_mode='copy')
    pkg_def.add_dir(out_dir)

    api.cipd.create_from_pkg(pkg_def=pkg_def,
                             refs=['latest'],
                             tags={
                                 'git_revision': revision,
                                 'jiri_snapshot': sdk_id,
                             })


def GenTests(api):

    def AddHashProperty(build):
        build.output.properties[ISOLATED_OUTPUT_KEY] = '###HASH###'
        return build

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
    ) + api.properties(tryjob=True)

    ci_subbuilds = api.buildbucket.simulated_collect_output(
        builds=[
            AddHashProperty(api.buildbucket.ci_build_message(status='SUCCESS')),
            AddHashProperty(api.buildbucket.ci_build_message(status='SUCCESS'))
        ],
        step_name='collect sdk build results')
    ci_subbuilds_failure = api.buildbucket.simulated_collect_output(
        builds=[
            AddHashProperty(api.buildbucket.ci_build_message(status='FAILURE')),
            AddHashProperty(api.buildbucket.ci_build_message(status='FAILURE'))
        ],
        step_name='collect sdk build results')
    cq_subbuilds = api.buildbucket.simulated_collect_output(
        builds=[
            AddHashProperty(
                api.buildbucket.try_build_message(status='SUCCESS')),
            AddHashProperty(api.buildbucket.try_build_message(status='SUCCESS'))
        ],
        step_name='collect sdk build results')
    ci_subbuilds_with_images = api.buildbucket.simulated_collect_output(
        builds=[
            AddHashProperty(api.buildbucket.ci_build_message(status='SUCCESS')),
            AddHashProperty(api.buildbucket.ci_build_message(status='SUCCESS')),
            AddHashProperty(api.buildbucket.ci_build_message(status='SUCCESS')),
            AddHashProperty(api.buildbucket.ci_build_message(status='SUCCESS'))
        ],
        step_name='collect sdk build results')

    image_build = api.buildbucket.ci_build_message(
        builder='###SDK_IMAGE_BUILDER###', status='SUCCESS')
    image_build.output.properties['gcs_bucket'] = '###BUCKET###'

    ci_image_builds = api.buildbucket.simulated_collect_output(
        builds=[image_build], step_name='collect image build results')
    ci_image_builds_failure = api.buildbucket.simulated_collect_output(
        builds=[
            api.buildbucket.ci_build_message(builder='###SDK_IMAGE_BUILDER###',
                                             status='FAILURE')
        ],
        step_name='collect image build results')

    publish_properties = api.properties(
        publish=True,
        include_images={'###SDK_IMAGE###': '###SDK_IMAGE_BUILDER###'})

    yield (api.test('local_ci') + topaz_local_ci + ci_subbuilds)
    yield (api.test('local_ci_with_embedded') + topaz_local_ci +
           ci_subbuilds_with_images + api.properties(embedded_images=True))
    yield (api.test('local_cq') + topaz_local_cq + cq_subbuilds)
    yield (api.test('snapshot_ci') + topaz_local_ci +
           api.properties(checkout_snapshot=True) + ci_subbuilds)
    yield (api.test('snapshot_cq') + topaz_local_cq +
           api.properties(checkout_snapshot=True) + cq_subbuilds)
    yield (api.test('local_ci_mac') + topaz_local_ci +
           api.platform.name('mac') + ci_subbuilds)
    yield (api.test('global_ci') + topaz_global_ci + ci_subbuilds +
           ci_image_builds + publish_properties)
    yield (api.test('local_ci_build_failure') + topaz_global_ci +
           ci_subbuilds_failure)
    yield (api.test('global_ci_image_failure') + topaz_global_ci +
           ci_subbuilds + ci_image_builds_failure + publish_properties)
    yield (api.test('global_ci_new_upload') + topaz_global_ci + api.step_data(
        'upload raw-core-sdk.cipd search fuchsia/sdk/core/${platform} ' +
        'git_revision:%s' % revision, api.json.output({'result': []})) +
           ci_subbuilds + ci_image_builds + publish_properties)
