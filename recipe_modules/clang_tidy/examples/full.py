# Copyright 2013 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    'clang_tidy',
    'checkout',
    'recipe_engine/buildbucket',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/raw_io',
    'recipe_engine/step',
]


def RunSteps(api):
  checkout_dir = api.checkout.deprecated_fuchsia_checkout(
      path=api.path['start_dir'],
      build=api.buildbucket.build,
      manifest='manifest/minimal',
      remote='tools',
  ).root_dir
  zircon_dir = checkout_dir.join('zircon')
  build_dir = api.path['start_dir'].join('out')
  zircon_build_dir = api.path['start_dir'].join('zircon')
  project = 'project'
  compile_commands = api.clang_tidy.gen_compile_commands(
      zircon_dir, zircon_build_dir, checkout_dir, build_dir, project)

  project = 'fuchsia'
  compile_commands = api.clang_tidy.gen_compile_commands(
      zircon_dir, zircon_build_dir, checkout_dir, build_dir, project)

  all_checks = api.clang_tidy.run('step one', checkout_dir, compile_commands)
  one_check = api.clang_tidy.run('step two', checkout_dir, compile_commands,
                                 ['-*', 'fuchsia-default-arguments'])

  api.clang_tidy.get_line_from_offset('path/to/file', 12)
  api.clang_tidy.get_line_from_offset('other/path/to/file', 65)


def GenTests(api):
  read_output = '''test
newline output
'''

  has_errors_json = {
      'Diagnostics': [{
          'FileOffset': 1,
          'DiagnosticName': 'check',
          'Message': 'error',
          'FilePath': 'path/to/file'
      }]
  }

  yield (api.test('basic') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/tools') + api.step_data(
          'step one.load yaml', stdout=api.json.output(has_errors_json)) +
         api.step_data('step two.load yaml', stdout=api.json.output('')))

  yield (api.test('error') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/tools') +
         api.step_data('step one.clang-tidy-diff.py', retcode=1))
