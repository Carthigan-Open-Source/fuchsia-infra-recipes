# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for rolling CIPD prebuilts which depend on other prebuilts.

Version dependencies are defined in a file called versions.json on the root
folder of the CIPD package. This recipe reads the dependencies and validate
the correct versions are already in the tree. If all the dependencies are
satisfied then the new CIPD package is rolled if not it will just present
a message notifying is waiting for a given version.
"""
import copy

from recipe_engine.config import List
from recipe_engine.post_process import StatusSuccess
from recipe_engine.recipe_api import Property

DEPS = [
    'infra/jiri',
    'recipe_engine/context',
    'recipe_engine/properties',
    'recipe_engine/step',
]

PROPERTIES = {
    'project':
        Property(kind=str, help='Jiri remote manifest project', default=None),
    'manifest':
        Property(kind=str, help='Jiri manifest to use'),
    'remote':
        Property(kind=str, help='Remote manifest repository'),
    'import_in':
        Property(
            kind=str, help='Path to the manifest to edit relative to $project'),
    'packages':
        Property(
            kind=List(str),
            help='The list of CIPD packages to update in $import_in'),
    'debug_symbol_attribute':
        Property(
            kind=str,
            default='debug-symbols',
            help='Jiri attribute to match debug symbol packages'),
    'debug_symbol_bucket':
        Property(
            kind=str,
            default=None,
            help='GCS bucket to upload debug symbols upon successful roll'),
    'lockfiles':
        Property(
            kind=List(str),
            default=(),
            help=('The list of lockfiles to update in "${manifest}=${lockfile}"'
                  'format')),
    'dry_run':
        Property(
            kind=bool,
            default=False,
            help=('Whether to dry-run the auto-roller (CQ+1 and abandon the '
                  'change)')),
    'tag':
        Property(
            kind=str,
            default='version',
            help=('A CIPD tag common to all $packages where a common version '
                  'can be extracted')),
    'ref':
        Property(
            kind=str,
            default='latest',
            help='A common CIPD ref to resolve when rolling a set of packages'),
    'owners':
        Property(
            kind=List(str),
            default=(),
            help=('The owners responsible for watching this roller '
                  '(example: "username@google.com").')),
}


def RunSteps(api, project, manifest, remote, import_in, packages,
             debug_symbol_attribute, debug_symbol_bucket, lockfiles, dry_run,
             tag, ref, owners):
  del (import_in, packages, debug_symbol_attribute, debug_symbol_bucket,
       lockfiles, dry_run, tag, ref)
  with api.context(infra_steps=True):
    if owners:
      with api.step.nest('owners') as owners_presentation:
        owners_presentation.step_summary_text = ', '.join(owners)

    api.jiri.init(use_lock_file=True)
    api.jiri.import_manifest(manifest, remote, project)
    api.jiri.update(run_hooks=False)
    api.jiri.run_hooks()


def GenTests(api):
  properties = {
      'project': 'integration',
      'manifest': 'minimal',
      'remote': 'https://fuchsia.googlesource.com',
      'import_in': 'fuchsia/prebuilts',
      'packages': ['flutter/fuchsia'],
      'lockfiles': ['integration/flower=integration/jiri.lock'],
      'tag': 'git_revision'
  }
  default_properties = api.properties(**properties)
  yield (api.test('default') + default_properties +
         api.post_process(StatusSuccess))

  properties_with_owners = copy.deepcopy(properties)
  properties_with_owners['owners'] = ['abc@google.com']
  owner_properties = api.properties(**properties_with_owners)
  yield (api.test('owners') + owner_properties +
         api.post_process(StatusSuccess))
