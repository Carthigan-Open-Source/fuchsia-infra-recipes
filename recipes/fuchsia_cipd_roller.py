# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for rolling CIPD prebuilts into Fuchsia."""

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

DEPS = [
    'infra/auto_roller',
    'infra/jiri',
    'recipe_engine/cipd',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/json',
    'recipe_engine/path',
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
    'lockfiles':
        Property(
            kind=List(str),
            default=[],
            help=
            'The list of lockfiles to update in "${manifest}=${lockfile}" format'),
    'dry_run':
        Property(
            kind=bool,
            default=False,
            help=
            'Whether to dry-run the auto-roller (CQ+1 and abandon the change)'),
    'tag':
        Property(
            kind=str,
            default='version',
            help=
            'A CIPD tag common to all $packages where a common version can be extracted'
        )
}

COMMIT_MESSAGE = """[roll] Roll CIPD packages:

{packages}

To: {version}

Test: CQ
"""


def GetTagsFromCIPD(api, cipd_pkg, tag):
  cipd_tags = api.cipd.describe(cipd_pkg, 'latest').tags
  return set(
      [cipd_tag.tag for cipd_tag in cipd_tags if cipd_tag.tag.startswith(tag)])


def RunSteps(api, project, manifest, remote, import_in, packages, lockfiles, dry_run, tag):
  api.jiri.ensure_jiri()

  with api.context(infra_steps=True):
    api.jiri.init(use_lock_file=True)
    api.jiri.import_manifest(manifest, remote, project)
    api.jiri.update(run_hooks=False)

  project_dir = api.path['start_dir'].join(*project.split('/'))

  # Populate the set of tags.
  tags = GetTagsFromCIPD(api, packages[0], tag)

  # Get the intersection of tags.
  if (len(packages) > 1):
    for cipd_pkg in packages[1:]:
      tags = tags.intersection(GetTagsFromCIPD(api, cipd_pkg, tag))

  # Check if the intersection of tag exists.
  if not tags:
    api.step('unable to find common <tag> to roll', None)
    return

  # All the instances of tag point to the same 'instance_id'
  # Take the first one.
  version = list(tags)[0]

  with api.context(cwd=project_dir):
    changes = api.jiri.edit_manifest(
        import_in, packages=[(package, version) for package in packages])

    if len(changes['packages']) == 0:
      api.step('manifest up-to-date; nothing to roll', None)
      return

    # Update the lockfiles.
    for lock_entry in lockfiles:
      fields = lock_entry.split('=')
      manifest = fields[0]
      lock = fields[1]
      api.jiri.resolve(local_manifest=True, output=lock, manifests=[manifest])

    message = COMMIT_MESSAGE.format(packages=packages, version=version)

    # Land the changes.
    api.auto_roller.attempt_roll(
        gerrit_project=project,
        repo_dir=project_dir,
        commit_message=message,
        dry_run=dry_run,
    )


def GenTests(api):
  default_packages = [
      'chromium/fuchsia/webrunner-arm64', 'chromium/fuchsia/webrunner-amd64',
      'chromium/fuchsia/fidl'
  ]
  default_lockfiles = [
      'integration/flower=integration/jiri.lock',
  ]

  default_properties = api.properties(
      project='integration',
      manifest='minimal',
      remote='https://fuchsia.googlesource.com',
      import_in='chromium/chromium',
      packages=default_packages,
      lockfiles=default_lockfiles)

  yield (api.test('default') + default_properties + api.step_data(
      'cipd describe chromium/fuchsia/fidl',
      api.cipd.example_describe(
          package_name='chromium/fuchsia/fidl',
          version='GDGGW7Xs89z2apGaYf1mDvbQuHfYIoPexfedNzvKodUC',
          test_data_tags=[
              'version:70.0.3538.30',
              'version:70.0.3538.29',
          ])) + api.step_data(
              'cipd describe chromium/fuchsia/webrunner-amd64',
              api.cipd.example_describe(
                  package_name='chromium/fuchsia/webrunner-amd64',
                  version='r2S5xldLzzfJa2VzOYgoC6TsIWePSDLBI5FRywd_gHAC',
                  test_data_tags=[
                      'version:70.0.3538.30',
                  ])) +
         api.step_data(
             'cipd describe chromium/fuchsia/webrunner-arm64',
             api.cipd.example_describe(
                 package_name='chromium/fuchsia/webrunner-arm64',
                 version='mKI1nni0SW4F1cQAuYnkYU_RtDv47noSKO9vGHJVjzYC',
                 test_data_tags=[
                     'version:70.0.3538.30',
                 ])) + api.step_data('check if done (0)',
                                     api.auto_roller.dry_run()))

  yield (
      api.test('no latest version match') + default_properties + api.step_data(
          'cipd describe chromium/fuchsia/fidl',
          api.cipd.example_describe(
              package_name='chromium/fuchsia/fidl',
              version='GDGGW7Xs89z2apGaYf1mDvbQuHfYIoPexfedNzvKodUC',
              test_data_tags=[
                  'version:70.0.3538.30',
              ])) + api.step_data(
                  'cipd describe chromium/fuchsia/webrunner-amd64',
                  api.cipd.example_describe(
                      package_name='chromium/fuchsia/webrunner-amd64',
                      version='r2S5xldLzzfJa2VzOYgoC6TsIWePSDLBI5FRywd_gHAC',
                      test_data_tags=[
                          'version:70.0.3538.30',
                      ])) +
      api.step_data(
          'cipd describe chromium/fuchsia/webrunner-arm64',
          api.cipd.example_describe(
              package_name='chromium/fuchsia/webrunner-arm64',
              version='mKI1nni0SW4F1cQAuYnkYU_RtDv47noSKO9vGHJVjzYC',
              test_data_tags=[
                  'version:70.0.3538.29',
              ])))

  yield (
      api.test('noop') + default_properties + api.step_data(
          'cipd describe chromium/fuchsia/fidl',
          api.cipd.example_describe(
              package_name='chromium/fuchsia/fidl',
              version='GDGGW7Xs89z2apGaYf1mDvbQuHfYIoPexfedNzvKodUC',
              test_data_tags=[
                  'version:70.0.3538.30',
              ])) + api.step_data(
                  'cipd describe chromium/fuchsia/webrunner-amd64',
                  api.cipd.example_describe(
                      package_name='chromium/fuchsia/webrunner-amd64',
                      version='r2S5xldLzzfJa2VzOYgoC6TsIWePSDLBI5FRywd_gHAC',
                      test_data_tags=[
                          'version:70.0.3538.30',
                      ])) +
      api.step_data(
          'cipd describe chromium/fuchsia/webrunner-arm64',
          api.cipd.example_describe(
              package_name='chromium/fuchsia/webrunner-arm64',
              version='mKI1nni0SW4F1cQAuYnkYU_RtDv47noSKO9vGHJVjzYC',
              test_data_tags=[
                  'version:70.0.3538.30',
              ])) + api.step_data('jiri edit', api.json.output({
                  'packages': []
              })))
