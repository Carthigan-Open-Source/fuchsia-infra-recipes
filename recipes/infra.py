# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building and publishing infra tools.

This recipe builds one or more Go binaries in the specified project and
publishes them all to CIPD.  If one or more tests for any package in the
project fail, or one or more packages fail to build, execution stops and no
packages are uploaded.
"""

from recipe_engine.recipe_api import Property

DEPS = [
    'infra/checkout',
    'infra/jiri',
    'infra/git',
    'infra/go',
    'recipe_engine/buildbucket',
    'recipe_engine/cipd',
    'recipe_engine/context',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/url',
    'recipe_engine/platform',
    'recipe_engine/properties',
    'recipe_engine/raw_io',
    'recipe_engine/step',
]

PROPERTIES = {
    'project':
        Property(kind=str, help='Jiri remote manifest project', default=None),
    'manifest':
        Property(kind=str, help='Jiri manifest to use'),
    'remote':
        Property(kind=str, help='Remote manifest repository'),
    'cipd_path':
        Property(
            kind=str,
            help='The CIPD base path to use for package uploads',
            default='fuchsia/infra'),
    'tryjob':
        Property(
            kind=bool,
            help='Whether or not this is part of a tryjob',
            default=False),
}

# The current list of platforms that we build for.
GO_OS_ARCH = (
    ('linux', 'amd64'),
    ('linux', 'arm64'),
    ('darwin', 'amd64'),
)

# A JSON file at the root of the git project which lists the packages to publish.
PACKAGES_TO_PUBLISH_FILE = "packages_to_publish.json"


def UploadPackage(api, bin_name, bin_dir, cipd_path, install_mode, revision,
                  remote, platform):
  """
  Creates and uploads a CIPD package containing the tool at bin_dir/bin_name.

  The tool is published to CIPD under the path '$cipd_path/$bin_name/$platform'

  Args:
    bin_dir: The absolute path to the parent directory of bin_name.
    bin_name: The name of the tool binary
    cipd_path: The CIPD base path to use for package uploads
    install_mode: CIPD client install mode. See CIPD PackageDefinition.
  """

  cipd_pkg_name = '%s/%s/%s' % (cipd_path, bin_name, platform)
  pins = api.cipd.search(cipd_pkg_name, 'git_revision:%s' % revision)
  if pins:
    api.step('Package is up-to-date', cmd=None)
    return

  pkg_def = api.cipd.PackageDefinition(
      package_name=cipd_pkg_name,
      package_root=bin_dir,
      install_mode=install_mode,
  )
  pkg_def.add_file(bin_dir.join(bin_name))

  api.cipd.create_from_pkg(
      pkg_def,
      refs=['latest'],
      tags={
          'git_repository': remote,
          'git_revision': revision,
      },
  )


def ParsePublishOptions(pkg):
  """
  Parse a package's publish options.

  Args:
    pkg (str|dict): Package's publish options.
      If str: Path to package source.
      If dict:
        required keys:
          path (str): Path to package source.
        optional keys:
          install_mode (None|'copy'|'symlink'): CIPD client install mode.
            See CIPD PackageDefinition. Defaults to None.

  Returns:
    A tuple of:
      str: Path to package source.
      str: Binary name.
      None|'copy'|'symlink': CIPD client install mode. Defaults to None.
  """
  if isinstance(pkg, dict):
    source_path = pkg['path']
    install_mode = pkg.get('install_mode', None)
  else:
    source_path = pkg
    install_mode = None
  bin_name = source_path.split('/')[-1]
  return source_path, bin_name, install_mode


def RunSteps(api, cipd_path, project, manifest, remote, tryjob):
  api.jiri.ensure()
  api.go.ensure()

  build_input = api.buildbucket.build.input

  # Checkout the project at the specified patch.
  with api.context(infra_steps=True):
    api.checkout.with_options(
        path=api.path['start_dir'],
        manifest=manifest,
        remote=remote,
        project=project,
        build_input=build_input,
    )

  # A string representing the absolute path where Jiri places the project.
  path = api.jiri.project([project]).json.output[0]['path']

  with api.context(cwd=api.path['start_dir'].join(path)):
    # Run all tests in the project.
    api.go('test', '-v', './...')
    bin_dir = api.path.mkdtemp('infra')

    # Load packages from PACKAGES_TO_PUBLISH_FILE if present.
    packages = ()
    if api.path.exists(
        api.path.join(api.context.cwd, PACKAGES_TO_PUBLISH_FILE)):
      step_result = api.json.read('read packages', PACKAGES_TO_PUBLISH_FILE)
      packages = step_result.json.output

    for goos, goarch in GO_OS_ARCH:
      env = {'GOOS': goos, 'GOARCH': goarch}
      platform = '%s-%s' % (goos.replace('darwin', 'mac'), goarch)
      with api.context(env=env):
        with api.step.nest('CIPD packages'):
          for pkg in packages:
            source_path, bin_name, install_mode = ParsePublishOptions(pkg)
            api.go('build', '-o', bin_dir.join(bin_name), source_path)

            # Upload to CIPD.
            if not tryjob:
              revision = str(build_input.gitiles_commit.id)
              assert revision
              UploadPackage(api, bin_name, bin_dir, cipd_path, install_mode,
                            revision, remote, platform)


def GenTests(api):
  revision = 'a1b2c3'

  ci_build = api.buildbucket.ci_build(
      git_repo='https://fuchsia.googlesource.com/infra/infra',
      revision=revision,
  )
  try_build = api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/infra/infra',)

  def packages_to_publish_file(packages=()):
    return (
        # Make sure PACKAGES_TO_PUBLISH_FILE exists.
        api.path.exists(api.path['start_dir'].join(
            'path', 'to', 'infra', 'infra', PACKAGES_TO_PUBLISH_FILE)) +

        # Put the list of packages to update into the file.
        api.step_data('read packages', api.json.output(packages)))

  # Tests execution in the event that CIPD doesn't yet have this tool at the
  # specified revision.
  yield (api.test('cipd_is_missing_revision') + ci_build + api.properties(
      project='infra/infra',
      manifest='infra/infra',
      remote='https://fuchsia.googlesource.com/infra/infra'
  ) + packages_to_publish_file([
      'fuchsia.googlesource.com/infra/infra/cmd/catapult',
      # Test expanded package publish options.
      {
          'path': 'fuchsia.googlesource.com/infra/infra/cmd/foobar',
          'install_mode': 'copy',
      }
  ]) + api.step_data(
      'CIPD packages.cipd search fuchsia/infra/catapult/linux-amd64 git_revision:%s'
      % revision,
      api.json.output({'result': []}),
  ) + api.step_data(
      'CIPD packages.cipd search fuchsia/infra/foobar/linux-amd64 git_revision:%s'
      % revision,
      api.json.output({'result': []}),
  ))

  # Tests execution in the event that CIPD already has this tool at the
  # specified revision.
  yield (api.test('cipd_has_revision') + ci_build + api.properties(
      project='infra/infra',
      manifest='infra/infra',
      remote='https://fuchsia.googlesource.com/infra/infra'
  ) + packages_to_publish_file([
      'fuchsia.googlesource.com/infra/infra/cmd/catapult'
  ]) + api.step_data(
      'CIPD packages.cipd search fuchsia/infra/catapult/linux-amd64 git_revision:%s'
      % revision,
      api.cipd.example_search(
          'go/cmd/github.com/golang/dep/linux-amd64:%s' % revision),
  ))

  # Tests execution in the event that this is a tryjob.
  yield (api.test('read_packages_from_file') + ci_build +
         packages_to_publish_file(['fx/pkg1', 'fx/pkg2']) + api.properties(
             project='infra/infra',
             manifest='infra/infra',
             tryjob=True,
             remote='https://fuchsia.googlesource.com/infra/infra'))

  # Tests execution in the event that this is a tryjob.
  yield (api.test('cq_and_cipd_has_revision') + try_build +
         packages_to_publish_file(
             ['fuchsia.googlesource.com/infra/infra/cmd/catapult']) +
         api.properties(
             project='infra/infra',
             manifest='infra/infra',
             tryjob=True,
             remote='https://fuchsia.googlesource.com/infra/infra'))
