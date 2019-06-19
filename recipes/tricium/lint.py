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
    'recipe_engine/properties',
    'recipe_engine/raw_io',
    'recipe_engine/step',
    'recipe_engine/tricium',
]

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

# namedtuple representing a linter.
# |category| is the name of the linter.
# |args| is a list of arguments to pass the linter executable.
# |path| is the path from the cipd root to the linter executable.
# |warning| is the warning Tricium will emit (modulo the file name).
Linter = collections.namedtuple('Linter',
                                ('category', 'args', 'path', 'warning'))
ClangTidy = Linter(
    category='ClangTidy',
    args=[],
    path=(),
    warning='%s: %s',
)

EXT_TO_FORMATTER = {
    '.c': [ClangTidy],
    '.cc': [ClangTidy],
    '.cpp': [ClangTidy],
    '.h': [ClangTidy],
    '.hh': [ClangTidy],
    '.hpp': [ClangTidy],
    '.go': [],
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

  errors = api.clang_tidy.run('clang-tidy', checkout.root_dir, compile_commands)

  # We iterate through all produced error sets...
  for check in errors:
    # ...and for each check, iterate through all the errors it produced...
    for err in errors[check]:
      # ...and extract the information from that error for a comment.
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

  if 'ClangTidy' in linters:
    run_clang_tidy(api, checkout, name, ClangTidy)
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

  yield (api.test('default') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/topaz',) + api.properties(
          manifest='topaz/topaz',
          project='integration',
          name='topaz',
          remote='https://fuchsia.googlesource.com/topaz',
          ref='HEAD',
          linters=['ClangTidy'],
          paths=['path/to/file', 'other/path/to/file']) + api.step_data(
              'clang-tidy.load yaml', stdout=api.json.output(has_errors_json)))

  yield (api.test('fuchsia') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/fuchsia',) + api.properties(
          manifest='stem',
          project='integration',
          name='fuchsia',
          remote='https://fuchsia.googlesource.com/fuchsia',
          ref='HEAD',
          linters=['ClangTidy'],
          paths=['path/to/file', 'other/path/to/file']) + api.step_data(
              'clang-tidy.load yaml', stdout=api.json.output(has_errors_json)))
