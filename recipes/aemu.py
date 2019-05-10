# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building AEMU."""

from recipe_engine.config import Enum, ReturnSchema, Single
from recipe_engine.recipe_api import Property

DEPS = [
    'infra/git',
    'infra/gitiles',
    'infra/macos_sdk',
    'recipe_engine/buildbucket',
    'recipe_engine/cipd',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/isolated',
    'recipe_engine/path',
    'recipe_engine/platform',
    'recipe_engine/python',
    'recipe_engine/runtime',
    'recipe_engine/step',
]


def upload_isolated(api, pkg_dir):
  isolated = api.isolated.isolated(pkg_dir)
  isolated.add_dir(pkg_dir)
  return isolated.archive('isolate')


def upload_package(api, pkg_name, pkg_dir, repository, revision):
  cipd_pkg_name = 'fuchsia/' + pkg_name
  pkg_def = api.cipd.PackageDefinition(
      package_name=cipd_pkg_name, package_root=pkg_dir, install_mode='copy')
  pkg_def.add_dir(pkg_dir)
  pkg_def.add_version_file('.versions/%s.cipd_version' % cipd_pkg_name)

  cipd_pkg_file = api.path['cleanup'].join(pkg_name.replace('/', '_') + '.cipd')
  api.cipd.build_from_pkg(
      pkg_def=pkg_def,
      output_package=cipd_pkg_file,
  )

  cipd_pins = api.cipd.search(cipd_pkg_name, 'git_revision:' + revision)
  if cipd_pins:
    api.step('Package is up-to-date', cmd=None)
    return

  cipd_pin = api.cipd.register(
      package_name=cipd_pkg_name,
      package_path=cipd_pkg_file,
      refs=['latest'],
      tags={
          'git_repository': repository,
          'git_revision': revision,
      },
  )


def RunSteps(api):
  api.gitiles.ensure_gitiles()
  build_input = api.buildbucket.build_input
  if build_input.gitiles_commit.host and build_input.gitiles_commit.project:
    repository = 'https://%s/%s' % (build_input.gitiles_commit.host,
                                    build_input.gitiles_commit.project)
  else:  # pragma: no cover
    repository = 'https://android.googlesource.com/platform/external/qemu'
  if build_input.gitiles_commit.id:
    revision = build_input.gitiles_commit.id
  else:  # pragma: no cover
    revision = api.gitiles.refs(repository).get('refs/heads/emu-master-dev',
                                                None)

  repo_dir = api.path['start_dir'].join('repo')
  api.git.checkout(
      'https://gerrit.googlesource.com/git-repo',
      path=repo_dir,
      ref='refs/heads/stable')
  with api.context(cwd=repo_dir):
    api.git('checkout', '-b', 'default')

  src_dir = api.path['start_dir'].join('aemu', 'src')
  api.file.ensure_directory('aemu src dir', src_dir)
  install_dir = api.path['start_dir'].join('aemu', 'install')
  with api.context(cwd=src_dir):
    api.step('repo init', [
        repo_dir.join('repo'), 'init', '-u',
        'https://android.googlesource.com/platform/manifest', '-b',
        'emu-master-dev'
    ])
    api.step('repo sync',
             [repo_dir.join('repo'), 'sync',
              '-j%d' % api.platform.cpu_count])
    qemu_dir = src_dir.join('external', 'qemu')
    with api.macos_sdk(), api.context(cwd=qemu_dir):
      api.python(
          'cmake',
          qemu_dir.join('android', 'build', 'python', 'cmake.py'),
          ['--dist', install_dir],
          venv=api.resource('cmake.vpython'))

  pkg_dir = qemu_dir.join('objs', 'distribution', 'emulator')

  upload_isolated(api, pkg_dir)

  if api.buildbucket.builder_id.bucket == 'prod':
    host_platform = '%s-%s' % (api.platform.name.replace('win', 'windows'), {
        'intel': {
            32: '386',
            64: 'amd64',
        },
        'arm': {
            32: 'armv6',
            64: 'arm64',
        },
    }[api.platform.arch][api.platform.bits])

    upload_package(api, 'third_party/aemu/' + host_platform, pkg_dir,
                   repository, revision)


def GenTests(api):
  yield (api.test('cipd_pkg_exists') + api.buildbucket.ci_build(
      project='fuchsia',
      bucket='prod',
      git_repo='https://android.googlesource.com/platform/external/qemu/',
      revision='a' * 40,
  ) + api.runtime(is_luci=True, is_experimental=False) +
         api.platform.name('linux'))
  yield (
      api.test('cipd_pkg_new') + api.buildbucket.ci_build(
          project='fuchsia',
          bucket='prod',
          git_repo='https://android.googlesource.com/platform/external/qemu/',
          revision='a' * 40,
      ) + api.runtime(is_luci=True, is_experimental=False) +
      api.platform.name('linux') + api.step_data(
          'cipd search fuchsia/third_party/aemu/linux-amd64 ' +
          'git_revision:' + 'a' * 40,
          api.cipd.example_search('fuchsia/third_party/aemu/linux-amd64', [])))
