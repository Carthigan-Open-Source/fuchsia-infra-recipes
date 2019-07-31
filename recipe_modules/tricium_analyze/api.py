# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

import os

FORMATTING_MESSAGE = '''File not formatted properly.
Run the following to format:

fx format-code --files=%s'''


class TriciumAnalyzeApi(recipe_api.RecipeApi):
  """API for running analyses on Tricium."""

  def __init__(self, analyses, *args, **kwargs):
    super(TriciumAnalyzeApi, self).__init__(*args, **kwargs)
    self._enabled = analyses

    self._ext_to_analysis = {
        '.c': [self._ClangFormat, self._ClangTidy],
        '.cc': [self._ClangFormat, self._ClangTidy],
        '.cpp': [self._ClangFormat, self._ClangTidy],
        '.dart': [self._DartFmt],
        '.h': [self._ClangFormat, self._ClangTidy],
        '.hh': [self._ClangFormat, self._ClangTidy],
        '.hpp': [self._ClangFormat, self._ClangTidy],
        '.fidl': [self._FidlFormat, self._FidlLint],
        '.gn': [self._GNFormat],
        '.gni': [self._GNFormat],
        '.go': [self._GoFmt, self._GoVet],
        '.py': [self._Yapf],
        '.rs': [self._RustFmt],
        '.star': [self._Yapf],
        '.ts': [self._ClangFormat],
    }

    # Track which analyses have been run, so that it can skip building/preprocessing.
    self._analyses_run = []
    self.__platform = None
    self.__gn_results = None

    # CIPD directory assumes a layout like //prebuilt/third_party:
    # cipd_dir
    #   clang
    #     linux-x64
    #       clang-format
    #       clang-tidy
    #   go
    #     linux-x64
    #       gofmt
    # ...
    self.cipd_dir = None
    self.checkout = None
    self.project = None

  @property
  def _gn_results(self):
    if not self.__gn_results:
      assert self.checkout
      # If any build-based analyzers are desired on topaz, experiences, etc.,
      # we should add these build config parameters to properties.
      self.__gn_results = self.m.build.gen(
          checkout_root=self.checkout.root_dir,
          fuchsia_build_dir=self.m.path['start_dir'].join('out', 'default'),
          target='x64',
          build_type='release',
          board='boards/x64.gni',
          product='products/core.gni',
          packages=['//bundles:kitchen_sink'],
      )
    return self.__gn_results

  @property
  def _platform(self):
    if not self.__platform:
      self.__platform = '%s-%s' % (
          self.m.platform.name.replace('win', 'windows'),
          {
              'intel': {
                  32: '386',
                  # Note that this is different from the CIPD norm (this is how
                  # //prebuilt/third_party is laid out).
                  64: 'x64',
              },
              'arm': {
                  32: 'armv6',
                  64: 'arm64',
              },
          }[self.m.platform.arch][self.m.platform.bits])
    return self.__platform

  def __call__(self, filename):
    """Run the relevant language's analyses over a file and post Tricium comments
    if errors are found.

    Args:
      filename (Path): Path to file.
    """
    assert self.cipd_dir
    with self.m.step.nest('analyze %s' % filename):
      _, ext = self.m.path.splitext(filename)
      if ext not in self._ext_to_analysis:
        return

      for analysis in self._ext_to_analysis[ext]:
        if analysis.__name__.lstrip('_') in self._enabled:
          analysis(filename)

  def _diff_format(self, category, filename):
    diff_result = self.m.git(
        'diff',
        '--name-only',
        name='check file formatting',
        stdout=self.m.raw_io.output()).stdout.strip().split('\n')

    for filename in diff_result:
      if filename:  # ignore whitespace-only lines
        self.m.tricium.add_comment('Format/%s' % category,
                                   FORMATTING_MESSAGE % filename, filename)
    self.m.git('reset', '--hard', 'HEAD', name='reset')

  def _FidlFormat(self, filename):
    assert self.checkout
    with self.m.step.nest('fidl-format'):
      # Both fidl-lint and fidl-format build the same thing.
      if 'FidlLint' not in self._analyses_run and 'FidlFormat' not in self._analyses_run:
        # Build the tool.
        self.m.build.ninja(
            checkout_root=self.checkout.root_dir,
            gn_results=self._gn_results,
            zircon_targets=['tools'],
            build_canonical_zircon_targets=False,
            build_fuchsia=False,
        )

      self.m.step('run', [
          self._gn_results.zircon_build_dir.join('tools', 'fidl-format'),
          '-i',
          filename,
      ])
    self._analyses_run.append('FidlFormat')
    self._diff_format('FidlFormat', filename)

  def _GoFmt(self, filename):
    with self.m.step.nest('gofmt'):
      self.m.step('run', [
          self.cipd_dir.join('go', self._platform, 'bin', 'gofmt'), '-w', '-s',
          filename
      ])
    self._analyses_run.append('GoFmt')
    self._diff_format('GoFmt', filename)

  def _GNFormat(self, filename):
    with self.m.step.nest('gn format'):
      self.m.step(
          'run',
          [self.cipd_dir.join('gn', self._platform, 'gn'), 'format', filename])
    self._analyses_run.append('GNFormat')
    self._diff_format('GNFormat', filename)

  def _RustFmt(self, filename):
    with self.m.step.nest('rustfmt'):
      self.m.step('run', [
          self.cipd_dir.join('rust', self._platform, 'bin', 'rustfmt'),
          filename,
      ])
    self._analyses_run.append('RustFmt')
    self._diff_format('RustFmt', filename)

  def _Yapf(self, filename):
    with self.m.step.nest('yapf'):
      self.m.step('run', [self.cipd_dir.join('yapf'), '--in-place', filename])
    self._analyses_run.append('YAPF')
    self._diff_format('YAPF', filename)

  def _DartFmt(self, filename):
    with self.m.step.nest('dartfmt'):
      self.m.step('run', [
          self.cipd_dir.join('dart', self._platform, 'bin', 'dartfmt'), '-w',
          filename
      ])
    self._analyses_run.append('DartFmt')
    self._diff_format('DartFmt', filename)

  def _ClangFormat(self, filename):
    # If clang-format has been run already, it needn't be run again as it runs on the whole diff.
    if 'ClangFormat' in self._analyses_run:
      return

    with self.m.step.nest('clang-format'):
      paths = self.m.git(
          'diff',
          '-U0',
          '--no-color',
          'HEAD^',
          name='get changed files',
          stdout=self.m.raw_io.output())

      self.m.python(
          name='clang-format-diff.py',
          script=self.cipd_dir.join('clang', self._platform, 'share', 'clang',
                                    'clang-format-diff.py'),
          args=[
              '-p1', '-i', '-style=file', '-sort-includes', '-binary',
              self.cipd_dir.join('clang', self._platform, 'bin', 'clang-format')
          ],
          stdin=self.m.raw_io.input_text(data=paths.stdout))

    self._analyses_run.append('ClangFormat')
    self._diff_format('ClangFormat', filename)

  def _FidlLint(self, filename):
    assert self.checkout
    with self.m.step.nest('fidl-lint'):
      # Both fidl-lint and fidl-format build the same thing.
      if 'FidlLint' not in self._analyses_run and 'FidlFormat' not in self._analyses_run:
        # Build the tool.
        self.m.build.ninja(
            checkout_root=self.checkout.root_dir,
            gn_results=self._gn_results,
            zircon_targets=['tools'],
            build_canonical_zircon_targets=False,
            build_fuchsia=False,
        )

      results = self.m.step(
          'run', [
              self._gn_results.zircon_build_dir.join('tools', 'fidl-lint'),
              '--format=json',
              filename,
          ],
          stdout=self.m.json.output()).stdout

      for result in results:
        self.m.tricium.add_comment(
            'Lint/FidlLint',
            result['message'],
            os.path.relpath(result['path'], str(self.checkout.root_dir)),
            start_line=result['start_line'],
            start_char=result['start_char'],
            end_line=result['end_line'],
            end_char=result['end_char'])

    self._analyses_run.append('FidlLint')

  def _GoVet(self, filename):
    with self.m.step.nest('go vet') as step:
      prev_cwd = self.m.context.cwd or self.m.path['start_dir']
      with self.m.context(cwd=prev_cwd.join(self.m.path.dirname(filename))):
        stderr = self.m.step(
            'run', [
                self.cipd_dir.join('go', self._platform, 'bin', 'go'), 'vet',
                '-json'
            ],
            stderr=self.m.raw_io.output()).stderr

      stderr_lines = stderr.splitlines()
      step.presentation.logs['stderr'] = stderr_lines
      # Unfortunately `go vet -json` does not output only valid JSON, so
      # we have to parse the output manually.
      # Look at the test cases in examples/ for the expected output format.
      result = None
      result_lines = []
      for line in stderr_lines:
        if result_lines:
          result_lines.append(line)
          # Ends the JSON object
          if line == '}':
            result = self.m.json.loads('\n'.join(result_lines))
            break
        # Empty JSON object
        elif line == '{}':
          result = {}
          break
        # Start new non-empty JSON object
        elif line == '{':
          assert not result_lines
          result_lines.append(line)

      assert result is not None

      for package in result:
        for error in result[package]:
          for warning in result[package][error]:
            pos = warning['posn'].split(':')
            self.m.tricium.add_comment(
                'Lint/GoVet',
                warning['message'],
                os.path.relpath(pos[0], str(self.checkout.root_dir)),
                start_line=pos[1],
                start_char=pos[2],
                end_line=pos[1],
                end_char=pos[2])
    self._analyses_run.append('GoVet')

  def _ClangTidy(self, filename):
    del filename  # unused
    # If clang-tidy has been run already, it needn't be run again as it runs on the whole diff.
    if 'ClangTidy' in self._analyses_run:
      return

    assert self.checkout
    assert self.project

    compile_commands, build_dir = self.m.clang_tidy.gen_compdb_and_generated_headers(
        self.checkout, self.project)

    with self.m.step.nest('clang-tidy'):
      errors = self.m.clang_tidy.run('run clang-tidy', self.checkout.root_dir,
                                     compile_commands)

      self.m.path.mock_add_paths('path/to/file')
      # We iterate through all produced error sets...
      for check in errors:
        # ...and for each check, iterate through all the errors it produced...
        for err in errors[check]:
          # ...and extract the information from that error for a comment.
          if not self.m.path.exists(
              err['DiagnosticMessage']
              ['FilePath']) or err['DiagnosticMessage']['FilePath'] == '':
            continue  # pragma: no cover

          # Extract the line and character for this warning.
          sline, schar = self.m.clang_tidy.get_line_from_offset(
              self.m.path.abspath(
                  build_dir.join(err['DiagnosticMessage']['FilePath'])),
              err['DiagnosticMessage']['FileOffset'])

          # Add the comment to Tricium.
          self.m.tricium.add_comment(
              'Lint/ClangTidy',
              '%s: %s' %
              (err['DiagnosticName'], err['DiagnosticMessage']['Message']),
              os.path.relpath(
                  str(err['DiagnosticMessage']['FilePath']),
                  str(self.checkout.root_dir)),
              start_line=sline,
              start_char=schar,
              end_line=sline,
              end_char=schar,
          )

    self._analyses_run.append('ClangTidy')
