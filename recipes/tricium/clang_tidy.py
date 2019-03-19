# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for running Tricium clang-format analyzer."""

import os

from contextlib import contextmanager

from recipe_engine.recipe_api import Property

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
    'checks':
        Property(
            kind=List(basestring),
            help='Checks for clang-tidy to run',
            default=['*']),
}


def RunSteps(api, project, manifest, remote, name, checks):
  with api.context(infra_steps=True):
    # TODO(juliehockett): This is a hack to make the checkout work as expected, since
    # Tricium still uses the v1 scheduling API and thus doesn't set the Gerrit project.
    # Remove this once we fully switch Tricium over to the v2 API.
    api.buildbucket.build.input.gerrit_changes[0].project = name

    api.checkout.with_options(
        path=api.path['start_dir'],
        manifest=manifest,
        remote=remote,
        project=project,
        build_input=api.buildbucket.build.input,
    )

  checkout_dir = api.path['start_dir']
  if name != 'fuchsia':
    checkout_dir = checkout_dir.join(name)
  zircon_dir = checkout_dir.join('zircon')
  build_dir = api.path['start_dir'].join('out', 'x64')
  zircon_build_dir = api.path['start_dir'].join('out', 'build-zircon')
  compile_commands = api.clang_tidy.gen_compile_commands(
      zircon_dir, zircon_build_dir, checkout_dir, build_dir, name)

  errors = api.clang_tidy.run('clang-tidy', checkout_dir, compile_commands,
                              checks)

  # We iterate through all produced error sets...
  for check in errors:
    # ...and for each check, iterate through all the errors it produced...
    for err in errors[check]:
      # ...and extract the information from that error for a comment.
      sline, schar = api.clang_tidy.get_line_from_offset(
          api.path.abspath(build_dir.join(err['FilePath'])), err['FileOffset'])
      api.tricium.add_comment(
          'ClangTidy/%s' % err['DiagnosticName'],
          '%s: %s' % (err['DiagnosticName'], err['Message']),
          os.path.relpath(str(err['FilePath']), str(checkout_dir)),
          start_line=sline,
          start_char=schar,
          end_line=sline,
          end_char=schar,
      )

  api.tricium.write_comments(dump=True)


def GenTests(api):
  has_errors_json = {
      'Diagnostics': [{
          'FileOffset': 12,
          'DiagnosticName': 'fuchsia-default',
          'Message': 'error',
          'FilePath': 'path/to/file'
      }]
  }

  yield (api.test('default') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/topaz',) + api.properties(
          manifest='topaz/topaz',
          project='integration',
          name='topaz',
          remote='https://fuchsia.googlesource.com/topaz',
          ref='HEAD',
          paths=['path/to/file', 'other/path/to/file']) + api.step_data(
              'clang-tidy.load yaml', stdout=api.json.output(has_errors_json)))

  yield (api.test('fuchsia') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/fuchsia',) + api.properties(
          manifest='stem',
          project='integration',
          name='fuchsia',
          remote='https://fuchsia.googlesource.com/fuchsia',
          ref='HEAD',
          paths=['path/to/file', 'other/path/to/file']) + api.step_data(
              'clang-tidy.load yaml', stdout=api.json.output(has_errors_json)))