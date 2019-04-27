# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api
from recipe_engine.config import List


class ClangTidyApi(recipe_api.RecipeApi):
  """ClangTidyApi provides support for ClangTidy."""

  def __init__(self, *args, **kwargs):
    super(ClangTidyApi, self).__init__(*args, **kwargs)
    self._cipd_dir = None

  def _ensure(self):
    if self._cipd_dir:
      return  # pragma: no cover
    self._cipd_dir = self.m.path['cleanup'].join('cipd', 'clang-tidy')
    with self.m.context(infra_steps=True):
      pkgs = self.m.cipd.EnsureFile()
      pkgs.add_package('fuchsia/clang/${platform}', 'goma')
      pkgs.add_package('gn/gn/${platform}', 'latest')
      self.m.cipd.ensure(self._cipd_dir, pkgs)

  def gen_compile_commands(self, zircon_dir, zircon_build_dir, source_dir,
                           build_dir, project):
    """Generate complete compilation database for a Fuchsia petal. Requires
    generating Zircon separately and merging the two.

    Args:
      zircon_dir (Path): Path to Zircon source root.
      zircon_build_dir (Path): Path to Zircon build root.
      source_dir (Path): Path to project source root.
      build_dir (Path): Path to project build root.
    """
    self._ensure()
    if project == 'fuchsia':
      packages = '"//bundles/buildbot:core"'
      project = ''
    else:
      packages = '"//%s/bundles/buildbot:core"' % project
      project = '%s/' % project

    with self.m.step.nest('generate compile_commands.json'):
      with self.m.context(cwd=zircon_dir):
        self.m.step('gn gen zircon', [
            self._cipd_dir.join('gn'),
            'gen',
            zircon_build_dir,
            '--export-compile-commands',
        ])
      with self.m.context(cwd=source_dir):
        self.m.step(
            'gn gen',
            [
                self._cipd_dir.join('gn'),
                'gen',
                build_dir,
                # TODO(juliehockett): We really need sane defaults.
                '--args=%s' % ' '.join([
                    'target_cpu="x64"',
                    'is_debug=true',
                    'import("//%sboards/x64.gni")' % project,
                    'import("//products/core.gni")',
                    'base_package_labels+=[%s]' % packages,
                ]),
                '--export-compile-commands',
            ])
    compdb = build_dir.join('compile_commands.json')
    zircon_compdb = zircon_build_dir.join('compile_commands.json')
    self.m.path.mock_add_paths(compdb)
    self.m.path.mock_add_paths(zircon_compdb)
    return self._merge_compile_commands(compdb, zircon_compdb)

  def _merge_compile_commands(self, compdb_file, zircon_compdb_file):
    compdb_merged = self.m.path['cleanup'].join('compile_commands.json')
    with self.m.step.nest('merge compdbs'):
      compdb = []
      compdb += self.m.json.read(
          'read zircon compdb',
          zircon_compdb_file,
          stdout=self.m.json.output(),
          step_test_data=lambda: self.m.json.test_api.output([{
              'command': 'clang++ zircon.cpp'
          }]),
        ).json.output

      compdb += self.m.json.read(
          'read compdb',
          compdb_file,
          stdout=self.m.json.output(),
          step_test_data=lambda: self.m.json.test_api.output([{
              'command': 'clang++ foo.cpp'
          }]),
        ).json.output
    compdb_raw = self.m.json.dumps(compdb, indent=2)
    self.m.file.write_raw('write merged compdb', compdb_merged, compdb_raw)
    self.m.step.active_result.presentation.logs[
        'compile_commands.json'] = compdb_raw.splitlines()
    return compdb_merged

  def get_line_from_offset(self, f, offset):
    """Get the file line and char number from a file offset.

    Clang-Tidy emits warnings that mark the location of the error by the char
    offset from the beginning of the file. This converts that number into a line
    and char position.

    Args:
      filename (str): Path to file.
      offset (int): Offset to convert.
    """
    file_data = self.m.file.read_text(
        'read %s' % f, f, test_data='''test

newlineoutput''')
    line = 1
    char = 1
    for i, c in enumerate(file_data):
      if i + 1 == offset:
        return line, char
      if c == '\n':
        line += 1
        char = 1
      else:
        char += 1
    return 0, 0

  def run(self, name, path, compile_commands, checks=['*']):
    """Runs clang-tidy on the most recent commit and returns parsed json output.

    Args:
      name (str): Name of the top-level step to present.
      path (Path): Path to the git respository to get the most recent commit.
      compile_commands (Path): Path to dir containing compile_commands.json.
      checks (List(str)): List of checks to run for clang-tidy (default is whatever
        is specified in the .clang-tidy file).
    """
    assert type(checks) == list
    assert len(checks) > 0
    self._ensure()
    clang_tidy = self._cipd_dir.join('bin', 'clang-tidy')
    clang_tidy_diff = self._cipd_dir.join('share', 'clang',
                                          'clang-tidy-diff.py')
    warnings_file = self.m.path['cleanup'].join('clang_tidy_fixes.yaml')

    with self.m.step.nest(name):
      with self.m.context(cwd=path):
        diff = self.m.git(
            'diff',
            '-U0',
            '--no-color',
            'HEAD^',
            name='get changed files',
            stdout=self.m.raw_io.output())
        step_result = self.m.python(
            name='clang-tidy-diff.py',
            script=clang_tidy_diff,
            args=[
                '-p1',
                '-path',
                compile_commands,
                '-checks',
                '"%s"' % ','.join(checks),
                '-export-fixes',
                warnings_file,
                '-clang-tidy-binary',
                clang_tidy,
            ],
            stdin=self.m.raw_io.input_text(data=diff.stdout),
            # This script may return 1 if there are compile
            # errors -- that's okay, since this is a linter
            # check. We'll log them below.
            ok_ret='any')

      assert (step_result.retcode in (0, 1))
      if step_result.retcode == 1:
        self.m.step.active_result.presentation.status = 'WARNING'
      return self._parse_warnings(warnings_file)

  def _parse_warnings(self, warnings_file):
    """Parse all warnings output by clang-tidy.

    Clang-Tidy issues warnings as follows:
      - DiagnosticName:  'check name'
        Message:         'error message'
        FileOffset:      <offset (int)>
        FilePath:        'file path'
        Replacements:
          - FilePath:        'replacement file path'
            Offset:          <replacement start offset (int)>
            Length:          <replacement length (int)>
            ReplacementText: 'replacement text'

    Args:
      raw_warnings (str): YAML-encoded warnings as output by the clang-tidy binary

    Returns:
      A dict of parsed warnings by check.
        Schema:
          {
            '<check name>': [
                {
                  'DiagnosticName':   'check name'
                  'Message':          'error message',
                  'StartLine':         <error start line (int)>,
                  'StartChar':         <error start char (int)>,
                  'Replacements': [
                      {
                        'File':       'replacement file path',
                        'StartLine':  <replacement start line (int)>,
                        'StartChar':  <replacement start char (int)>,
                        'EndLine':    <replacement end line (int)>,
                        'EndChar':    <replacement end char (int)>,
                        'Text':       'replacement text'
                      },
                      ...
                    ]
                },
                ...
              ],
            '<other check name>': [ ... ]
          }
    """
    self.m.path.mock_add_paths(warnings_file)
    if not self.m.path.exists(warnings_file):
      return {}  # pragma: no cover
    parsed_results = self.m.python(
        'load yaml',
        self.resource('parse_yaml.py'),
        args=[warnings_file],
        stdout=self.m.json.output(),
        venv=self.resource('clang-tidy.vpython')).stdout
    if not parsed_results:
      return {}
    all_warnings = {}
    for warning in parsed_results['Diagnostics']:
      if warning['DiagnosticName'] not in all_warnings:
        all_warnings[warning['DiagnosticName']] = []
      all_warnings[warning['DiagnosticName']].append(warning)
    return all_warnings
