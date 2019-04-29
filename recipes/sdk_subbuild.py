# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia SDKs."""

from contextlib import contextmanager
from copy import deepcopy

from recipe_engine.config import Enum, List
from recipe_engine.recipe_api import Property

import collections
import json

DEPS = [
    'infra/build',
    'infra/checkout',
    'infra/fuchsia',
    'infra/gsutil',
    'infra/jiri',
    'recipe_engine/buildbucket',
    'recipe_engine/isolated',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/step',
]

# These represent the location of the isolated hash in the output of this
# recipe.  They need to be kept in sync with sdk.py
ISOLATE_STEP_NAME = 'isolate artifacts'
ISOLATED_OUTPUT_KEY = 'isolated_output_hash'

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
    'ninja_targets':
    Property(kind=List(basestring),
             help='Ninja targets to build',
             default=[
                 'sdk/archive/topaz.tar.gz',
                 'sdk/archive/core.tar.gz',
                 'sdk/archive/fuchsia_dart.tar.gz',
             ]),
    'packages':
    Property(kind=List(basestring),
             help='Packages to build',
             default=['//topaz/packages/sdk:topaz']),
    'sdk_id':
    Property(kind=str, help='SDK version id'),
    'sdk_name':
    Property(
        kind=str,
        help='The name of the sdk to build.',
        default='core',
    )
}


def RunSteps(api, project, manifest, remote, checkout_snapshot, ninja_targets,
             packages, sdk_id, sdk_name):
    build = api.buildbucket.build

    revision = build.input.gitiles_commit.id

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

    build_output = api.build.with_options(
        build_dir=api.path['start_dir'].join('out'),
        checkout=checkout,
        target=api.properties.get('target'),
        build_type='release',
        product='products/terminal.gni',
        # TODO(DX-1415): move SDK tools back to universe_packages.
        packages=packages + ['//sdk/bundles:tools'],
        gn_args=['build_sdk_archives=true',
                 'sdk_id="%s"' % sdk_id],
        ninja_targets=ninja_targets,
    )

    archive_name = sdk_name
    # The 'core' sdk still carries the 'topaz' target name in GN, we need to
    # finish the swap.
    if sdk_name == 'core':
        archive_name = 'topaz'
    sdk_archive_path = build_output.fuchsia_build_dir.join(
        'sdk', 'archive', '%s.tar.gz' % archive_name)

    isolated = api.isolated.isolated(
        api.path.abs_to_path(api.path.dirname(sdk_archive_path)))

    isolated.add_file(path=sdk_archive_path)

    # Archive the isolated.
    sdk_archive_isolated_hash = isolated.archive(ISOLATE_STEP_NAME)

    api.step.active_result.presentation.properties[
        ISOLATED_OUTPUT_KEY] = sdk_archive_isolated_hash


def GenTests(api):
    revision = api.jiri.example_revision

    topaz_properties = api.properties(
        project='integration',
        manifest='fuchsia/topaz/topaz',
        remote='https://fuchsia.googlesource.com/integration',
        sdk_id='###SDK_ID###',
    )

    yield (api.test('basic') + topaz_properties + api.properties(target='x64'))
    yield (api.test('snapshot') + topaz_properties +
           api.properties(target='x64', checkout_snapshot=True) +
           api.buildbucket.ci_build())
    yield (api.test('snapshot_cq') + topaz_properties +
           api.properties(target='x64', checkout_snapshot=True, tryjob=True) +
           api.buildbucket.try_build())
