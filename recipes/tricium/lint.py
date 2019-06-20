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
    'recipe_engine/buildbucket',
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


def go_vet_parse(results, root_dir):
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


# namedtuple representing a linter.
# |category| is the name of the linter.
# |args| is a list of arguments to pass the linter executable.
# |path| is the path from the cipd root to the linter executable.
# |warning| is the warning Tricium will emit (modulo the file name).
Linter = collections.namedtuple(
    'Linter', ('category', 'args', 'path', 'warning', 'parse'))
ClangTidy = Linter(
    category='ClangTidy',
    args=[],
    path=(),
    warning='%s: %s',
    parse=None,
)

GoVet = Linter(
    category='GoVet',
    args=['vet', '-json'],
    path=('bin', 'go'),
    warning='%s',
    parse=go_vet_parse,
)

EXT_TO_LINTER = {
    '.c': [ClangTidy],
    '.cc': [ClangTidy],
    '.cpp': [ClangTidy],
    '.h': [ClangTidy],
    '.hh': [ClangTidy],
    '.hpp': [ClangTidy],
    '.go': [GoVet],
    '.rs': [],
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
}


def run_clang_tidy(api, checkout, name, linter):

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
            'Lint/%s_%s' % (linter.category, err['DiagnosticName']),
            linter.warning %
            (err['DiagnosticName'], err['DiagnosticMessage']['Message']),
            os.path.relpath(
                str(err['DiagnosticMessage']['FilePath']),
                str(checkout.root_dir)),
            start_line=sline,
            start_char=schar,
            end_line=sline,
            end_char=schar,
        )


def RunSteps(api, project, manifest, remote, name, linters):
  with api.context(infra_steps=True):
    # TODO(juliehockett): This is a hack to make the checkout work as expected, since
    # Tricium still uses the v1 scheduling API and thus doesn't set the Gerrit project.
    # Remove this once we fully switch Tricium over to the v2 API.
    api.buildbucket.build.input.gerrit_changes[0].project = name

    checkout = api.checkout.fuchsia_with_options(
        path=api.path['start_dir'],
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

  # clang-tidy parallelizes and deduplicates itself, so special-case it.
  if 'ClangTidy' in linters:
    run_clang_tidy(api, checkout, name, ClangTidy)

  with api.context(cwd=checkout.root_dir):
    # --diff-filter=d excludes deleted files, because we don't want to
    # check those for linting.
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
      if ext not in EXT_TO_LINTER:
        continue  # pragma: no cover

      for linter in EXT_TO_LINTER[ext]:
        # Check that this linter is on for this run. Also skip ClangTidy.
        if (linter.category not in linter or linter.category == 'ClangTidy'):
          continue  # pragma: no cover

        with api.step.nest('%s %s' % (linter.category, f)):
          # Run the linter tool.
          cmd = [cipd_dir.join(*linter.path)] + linter.args + [f]
          results = api.step('run', cmd, stdout=api.json.output()).stdout

          if results:
            comments = linter.parse(results, checkout.root_dir)
            for comment in comments:
              api.tricium.add_comment(
                  'Lint/%s' % linter.category,
                  linter.warning % comment.message,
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
      "hello": {
          "unreachable": [{
              "posn": "path/to/hello.go:9:2",
              "message": "unreachable code"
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
