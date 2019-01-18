# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for running Tricium FuchsiaFormat analyzer."""

from recipe_engine.config import Enum, List
from recipe_engine.recipe_api import Property

import collections
import re

DEPS = [
    'infra/checkout',
    'infra/git',
    'recipe_engine/buildbucket',
    'recipe_engine/cipd',
    'recipe_engine/context',
    'recipe_engine/json',
    'recipe_engine/file',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/python',
    'recipe_engine/raw_io',
    'recipe_engine/step',
    'recipe_engine/tricium',
]

# namedtuple representing a formatter.
# |category| is the name of the formatter.
# |args| is a list of arguments to pass the formatter executable.
# |path| is the path from the cipd root to the formatter executable.
# |warning| is the warning Tricium will emit (modulo the file name).
Formatter = collections.namedtuple('FormatterType',
                                   ('category', 'args', 'path', 'warning'))
ClangFormat = Formatter(
    category='ClangFormat',
    args=[
        '-style=file',
        '-fallback-style=Google',
        '-sort-includes',
    ],
    path=('share', 'clang', 'clang-format-diff.py'),
    warning=
    'File not formatted properly.\nRun the following to format:\n\nclang-format -i %s',
)

# TODO(juliehockett): Come up with a plan for addressing and integrating
# upstream formatter changes.
GNFormat = Formatter(
    category='GNFormat',
    args=['format'],
    path=['gn'],
    warning=
    'File not formatted properly.\nRun the following to format:\n\ngn format %s',
)

FORMATTERS = [ClangFormat]

EXT_TO_FORMATTER = {
    '.c': [ClangFormat],
    '.cc': [ClangFormat],
    '.cpp': [ClangFormat],
    '.h': [ClangFormat],
    '.hh': [ClangFormat],
    '.hpp': [ClangFormat],
    '.gn': [GNFormat],
    '.gni': [GNFormat],
    '.ts': [ClangFormat],
}

PROPERTIES = {
    'project':
        Property(kind=str, help='Manifest project name', default=None),
    'manifest':
        Property(kind=str, help='Jiri manifest to use', default=None),
    'remote':
        Property(kind=str, help='Manifest project remote', default=None),
    'formatters':
        Property(
            kind=List(basestring), help='Formatters to be run', default=[]),
    'name':
        Property(kind=str, help='Project for Jiri', default=None),
}


def run_clang_format(api, project_dir, cipd_dir, formatter):
  """Runs clang-format over the specified file and filters by changed line.

  Since C/C++ formatting is so contentious, this special-cases the clang-format
  analysis by filtering it based on changed lines in the patch. Other formatters
  don't need this, since other languages standardize their formats.

  Args:
    filename (str): Path to file.
    offset (int): Offset to convert.
  """
  with api.step.nest('clang-format'):
    with api.context(cwd=project_dir):
      paths = api.git(
          'diff',
          '-U0',
          '--no-color',
          'HEAD^',
          name='get changed files',
          stdout=api.raw_io.output())

      api.python(
          name='clang-format-diff.py',
          script=cipd_dir.join(*formatter.path),
          args=['-p1', '-i'],
          stdin=api.raw_io.input_text(data=paths.stdout))

      diff_result = api.git(
          'diff',
          '--name-only',
          name='check file formatting',
          stdout=api.raw_io.output()).stdout.strip().split('\n')

    for f in diff_result:
      api.tricium.add_comment('Format/%s' % formatter.category,
                              formatter.warning % f, f)


def RunSteps(api, project, manifest, remote, formatters, name):
  with api.context(infra_steps=True):
    # TODO(juliehockett): This is a hack to make the checkout work as expected, since
    # Tricium still uses the v1 scheduling API and thus doesn't set the Gerrit project.
    # Remove this once we fully switch Tricium over to the v2 API.
    api.buildbucket.build.input.gerrit_changes[0].project = name

    api.checkout.deprecated_checkout(
        path=api.path['start_dir'],
        manifest=manifest,
        remote=remote,
        project=project,
        build_input=api.buildbucket.build.input,
        run_hooks=False,)

  with api.step.nest('ensure_packages'):
    with api.context(infra_steps=True):
      cipd_dir = api.path['start_dir'].join('cipd')
      pkgs = api.cipd.EnsureFile()
      if 'ClangFormat' in formatters:
        pkgs.add_package('fuchsia/clang/${platform}', 'goma')
      if 'GNFormat' in formatters:
        pkgs.add_package('gn/gn/${platform}', 'latest')
      api.cipd.ensure(cipd_dir, pkgs)

  project_dir = api.path['start_dir'].join(*name.split('/'))

  if 'ClangFormat' in formatters:
    run_clang_format(api, project_dir, cipd_dir, ClangFormat)

  with api.context(cwd=project_dir):
    paths = api.git(
        'show',
        '--name-only',
        '--pretty=',
        name='get changed files',
        stdout=api.raw_io.output()).stdout.strip().split('\n')

    for f in paths:
      # Skip deleted files
      api.path.mock_add_paths('path/to/file.h')
      api.path.mock_add_paths('other/path/to/file.c')
      api.path.mock_add_paths('BUILD.gn')
      if not api.path.exists(f):
        continue

      _, ext = api.path.splitext(f)
      if ext not in EXT_TO_FORMATTER:
        continue

      for formatter in EXT_TO_FORMATTER[ext]:
        # Check that this formatter is on for this run. Also skip ClangFormat.
        if formatter.category not in formatters or formatter.category == 'ClangFormat':
          continue

        with api.step.nest('%s %s' % (formatter.category, f)):
          # Run the formatter tool.
          cmd = [cipd_dir.join(*formatter.path)] + formatter.args + [f]
          api.step('formatting %s' % f, cmd)

          diff_result = api.git(
              'diff',
              '--name-only',
              name='check %s formatting' % f,
              stdout=api.raw_io.output())

          if diff_result.stdout:
            api.tricium.add_comment('Format/%s' % formatter.category,
                                    formatter.warning % f, f)
            api.git('reset', '--hard', name='reset %s' % f)

  api.tricium.write_comments(dump=True)


def GenTests(api):

  show_output = """other/path/to/file.c\npath/to/file.h\ndeleted.txt\nBUILD.gn\n"""
  diff_output = """BUILD.gn"""

  yield (api.test('default') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/topaz',) + api.properties(
          manifest='topaz/topaz',
          project='integration',
          name='topaz',
          remote='https://fuchsia.googlesource.com/integration',
          ref='refs/changes/12345/2',
          formatters=['ClangFormat', 'GNFormat']) + api.step_data(
              'get changed files', api.raw_io.stream_output(show_output)) +
         api.step_data('GNFormat BUILD.gn.check BUILD.gn formatting',
                       api.raw_io.stream_output(diff_output)))

  yield (api.test('formatter_not_run') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/tools',) + api.properties(
          manifest='manifest/minimal',
          project='tools',
          remote='https://fuchsia.googlesource.com/tools',
          name='tools',
          ref='refs/changes/12345/2',
          formatters=['GNFormat'],
          paths=['path/to/file.h']) + api.step_data(
              'get changed files', api.raw_io.stream_output(show_output)))

  yield (api.test('no_formatters') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/tools',) + api.properties(
          manifest='manifest/minimal',
          project='tools',
          name='tools',
          remote='https://fuchsia.googlesource.com/tools',
          ref='refs/changes/12345/2',
          paths=['path/to/file.cpp']))
