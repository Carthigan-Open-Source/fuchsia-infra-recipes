# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for running Tricium clang-format analyzer."""

import os

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

import collections

DEPS = [
    'infra/checkout',
    'infra/clang_tidy',
    'infra/git',
    'infra/jiri',
    'recipe_engine/buildbucket',
    'recipe_engine/cipd',
    'recipe_engine/context',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/platform',
    'recipe_engine/properties',
    'recipe_engine/raw_io',
    'recipe_engine/step',
    'recipe_engine/tricium',
]

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

# namedtuple representing a comment produced by a linter's parse() function.
# |file| is the relevant filename.
# |message| is the linter message.
# |sline| is the starting line for the message.
# |schar| is the starting char for the message.
# |eline| is the starting line for the message.
# |echar| is the starting char for the message.
Comment = collections.namedtuple(
    'Comment', ('file', 'message', 'sline', 'schar', 'eline', 'echar'))

# All linter classes are expected to have the following API:
# category: str
# args: list(str)
# path: seq(str)
# parse: func(results, root_dir) -> list(Comment)


class GoVet(object):
  category = 'GoVet'
  args = ['vet', '-json']
  path = ('bin', 'go')

  @staticmethod
  def parse(results, root_dir):
    comments = []
    for package in results:
      for error in results[package]:
        for warning in results[package][error]:
          pos = warning['posn'].split(':')
          comments.append(
              Comment(
                  file=os.path.relpath(pos[0], str(root_dir)),
                  sline=pos[1],
                  schar=pos[2],
                  eline=pos[1],
                  echar=pos[2],
                  message=warning['message']))
    return comments


EXT_TO_LINTER = {
    '.go': [GoVet],
}

# NOTE: If these properties need to change, the configuration is not in
# services/cr-buildbucket.cfg. Rather, the property definitions live in
# internal configs in Chromium and the repo-specific overrides live in
# repositories/<repo>/tricium-[dev|prod].cfg.
PROPERTIES = {
    'project':
        Property(kind=str, help='Manifest project name', default=None),
    'manifest':
        Property(kind=str, help='Jiri manifest to use', default=None),
    'remote':
        Property(kind=str, help='Manifest project remote', default=None),
    'name':
        Property(kind=str, help='Project for Jiri', default=None),
    'linters':
        Property(kind=List(basestring), help='Linters to be run', default=[]),
    'cipd_packages':
        Property(
            kind=List(basestring),
            help='CIPD packages to fetch before running linters',
            default=[]),
    'cipd_versions':
        Property(
            kind=List(basestring),
            help='Versions of cipd_packages. Must have the same number of elements',
            default=[])
}


def run_clang_tidy(api, checkout, name):

  compile_commands, build_dir = api.clang_tidy.gen_compdb_and_generated_headers(
      checkout, name)

  with api.step.nest('clang-tidy'):
    errors = api.clang_tidy.run('run clang-tidy', checkout.root_dir,
                                compile_commands)

    api.path.mock_add_paths('path/to/file')
    # We iterate through all produced error sets...
    for check in errors:
      # ...and for each check, iterate through all the errors it produced...
      for err in errors[check]:
        # ...and extract the information from that error for a comment.
        if not api.path.exists(err['DiagnosticMessage']['FilePath']
                              ) or err['DiagnosticMessage']['FilePath'] == '':
          continue  # pragma: no cover
        sline, schar = api.clang_tidy.get_line_from_offset(
            api.path.abspath(
                build_dir.join(err['DiagnosticMessage']['FilePath'])),
            err['DiagnosticMessage']['FileOffset'])
        api.tricium.add_comment(
            'Lint/ClangTidy_%s' % err['DiagnosticName'],
            '%s: %s' %
            (err['DiagnosticName'], err['DiagnosticMessage']['Message']),
            os.path.relpath(
                str(err['DiagnosticMessage']['FilePath']),
                str(checkout.root_dir)),
            start_line=sline,
            start_char=schar,
            end_line=sline,
            end_char=schar,
        )


def RunSteps(api, project, manifest, remote, name, linters, cipd_packages,
             cipd_versions):
  with api.context(infra_steps=True):
    # TODO(juliehockett): This is a hack to make the checkout work as expected, since
    # Tricium still uses the v1 scheduling API and thus doesn't set the Gerrit project.
    # Remove this once we fully switch Tricium over to the v2 API.
    api.buildbucket.build.input.gerrit_changes[0].project = name

    checkout_root = api.path['start_dir']
    checkout = api.checkout.fuchsia_with_options(
        path=checkout_root,
        build=api.buildbucket.build,
        manifest=manifest,
        remote=remote,
        project=project,
    )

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

  cipd_dir = checkout.root_dir.join('buildtools', host_platform)

  if cipd_packages:
    with api.context(infra_steps=True):
      assert len(cipd_packages) == len(cipd_versions)
      ensure_file = api.cipd.EnsureFile()
      for pkg, version in zip(cipd_packages, cipd_versions):
        ensure_file.add_package(pkg, version)
      api.cipd.ensure(cipd_dir, ensure_file)

  # clang-tidy parallelizes and deduplicates itself, so special-case it.
  if 'ClangTidy' in linters:
    run_clang_tidy(api, checkout, name)

  jiri_projects = api.jiri.project(projects=[project]).json.output
  assert len(jiri_projects) == 1, str(jiri_projects)
  project_dir = checkout_root.join(jiri_projects[0]['path'])

  with api.context(cwd=project_dir):
    # --diff-filter=d excludes deleted files, because we don't want to lint
    # those.
    paths = api.git(
        'diff-tree',
        '--no-commit-id',
        '--name-only',
        '--diff-filter=d',
        '-r',
        'HEAD',
        name='get changed files',
        stdout=api.raw_io.output()).stdout.splitlines()

    for f in paths:
      _, ext = api.path.splitext(f)
      for linter in EXT_TO_LINTER.get(ext, ()):
        if linter.category not in linters:
          continue

        with api.step.nest('%s %s' % (linter.category, f)):
          # Run the linter tool.
          cmd = [cipd_dir.join(*linter.path)] + linter.args + [f]
          results = api.step('run', cmd, stdout=api.json.output()).stdout

          if results:
            comments = linter.parse(results, checkout.root_dir)
            for comment in comments:
              api.tricium.add_comment(
                  'Lint/%s' % linter.category,
                  comment.message,
                  comment.file,
                  start_line=comment.sline,
                  start_char=comment.schar,
                  end_line=comment.sline,
                  end_char=comment.schar,
              )

  api.tricium.write_comments(dump=True)


def GenTests(api):
  has_errors_json = {
      'Diagnostics': [{
          'DiagnosticMessage': {
              'FileOffset': 12,
              'Message': 'error',
              'FilePath': 'path/to/file'
          },
          'DiagnosticName': 'fuchsia-default',
      }]
  }

  go_vet_errors_json = {
      'hello': {
          'unreachable': [{
              'posn': 'path/to/hello.go:9:2',
              'message': 'unreachable code'
          }]
      }
  }

  yield (api.test('default') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/topaz',) + api.properties(
          manifest='topaz/topaz',
          project='integration',
          name='topaz',
          remote='https://fuchsia.googlesource.com/topaz',
          ref='HEAD',
          linters=['ClangTidy'],
          paths=['path/to/file', 'other/path/to/file']) + api.step_data(
              'clang-tidy.run clang-tidy.load yaml',
              stdout=api.json.output(has_errors_json)))

  yield (api.test('fuchsia') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/fuchsia',) + api.properties(
          manifest='stem',
          project='integration',
          name='fuchsia',
          remote='https://fuchsia.googlesource.com/fuchsia',
          ref='HEAD',
          linters=['ClangTidy'],
          paths=['path/to/file', 'other/path/to/file']) + api.step_data(
              'clang-tidy.run clang-tidy.load yaml',
              stdout=api.json.output(has_errors_json)))

  yield (api.test('govet') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/fuchsia',) + api.properties(
          manifest='stem',
          project='integration',
          name='fuchsia',
          remote='https://fuchsia.googlesource.com/fuchsia',
          ref='HEAD',
          linters=['GoVet']) + api.step_data(
              'get changed files', stdout=api.raw_io.output('hello.go\n')) +
         api.step_data(
             'GoVet hello.go.run', stdout=api.json.output(go_vet_errors_json)))

  yield (api.test('govet_skipped') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/fuchsia',) + api.properties(
          manifest='stem',
          project='integration',
          name='fuchsia',
          remote='https://fuchsia.googlesource.com/fuchsia',
          ref='HEAD',
          linters=['NotGoVet']) + api.step_data(
              'get changed files', stdout=api.raw_io.output('hello.go\n')))

  yield (api.test('cipd') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/fuchsia',) + api.properties(
          manifest='stem',
          project='integration',
          name='fuchsia',
          remote='https://fuchsia.googlesource.com/fuchsia',
          ref='HEAD',
          cipd_packages=['foo/bar'],
          cipd_versions=['some-cipd-version']))
