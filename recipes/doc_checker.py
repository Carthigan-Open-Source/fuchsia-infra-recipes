# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for checking docs are properly formatted.
Requires topaz source to be present in the manifest.
"""

from recipe_engine.recipe_api import Property

DEPS = [
    'infra/checkout',
    'recipe_engine/buildbucket',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/path',
    'recipe_engine/platform',
    'recipe_engine/properties',
    'recipe_engine/step',
]

PROPERTIES = {
    'project':
        Property(kind=str, help='Jiri remote manifest project', default=None),
    'manifest':
        Property(kind=str, help='Jiri manifest to use. Should include //topaz'),
    'remote':
        Property(kind=str, help='Remote manifest repository'),
}

DART_PUBSPEC = """name: doc_checker
dependencies:
  args:
    path: '../../../third_party/dart-pkg/pub/args'
  markdown:
    path: '../../../third_party/dart-pkg/pub/markdown'
  http:
    path: '../../../third_party/dart-pkg/pub/http'
  path:
    path: '../../../third_party/dart-pkg/pub/path'

dependency_overrides:
  args:
    path: '../../../third_party/dart-pkg/pub/args'
  markdown:
    path: '../../../third_party/dart-pkg/pub/markdown'
  http:
    path: '../../../third_party/dart-pkg/pub/http'
  path:
    path: '../../../third_party/dart-pkg/pub/path'
"""


def RunSteps(api, project, remote, manifest):
  checkout = api.checkout.fuchsia_with_options(
      path=api.path['start_dir'],
      build=api.buildbucket.build,
      manifest=manifest,
      remote=remote,
      project=project,
  )
  arch = {'intel': 'x', 'arm': 'arm'}
  platform_dirname = '%s-%s%d' % (api.platform.name, arch[api.platform.arch],
                                  api.platform.bits)
  dart_sdk_path = checkout.root_dir.join('topaz', 'tools', 'prebuilt-dart-sdk',
                                         platform_dirname, 'bin')
  doc_checker_dir = checkout.root_dir.join('topaz', 'tools', 'doc_checker')
  api.file.write_text('write doc_checker pubspec.yaml',
                      doc_checker_dir.join('pubspec.yaml'), DART_PUBSPEC)
  with api.context(cwd=doc_checker_dir):
    api.step('pub_install', [dart_sdk_path.join('pub'), 'install'])
  doc_checker_path = doc_checker_dir.join('bin', 'main.dart')
  with api.context(cwd=checkout.root_dir):
    api.step(
        'doc_check',
        [dart_sdk_path.join('dart'), doc_checker_path, '--local-links-only'])


def GenTests(api):
  yield (api.test('default_ci') + api.buildbucket.ci_build(
      git_repo='https://fuchsia.googlesource.com/topaz') + api.properties(
          manifest='fuchsia',
          remote='https://fuchsia.googlesource.com/manifest',
      ))
  yield (api.test('default_cq') + api.buildbucket.try_build(
      git_repo='https://fuchsia.googlesource.com/topaz') + api.properties(
          manifest='fuchsia',
          remote='https://fuchsia.googlesource.com/manifest',
      ))
