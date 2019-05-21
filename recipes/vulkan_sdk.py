# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for downloading and packaging Vulkan SDK."""

from recipe_engine.recipe_api import Property
from recipe_engine import config

DEPS = [
    'recipe_engine/archive',
    'recipe_engine/cipd',
    'recipe_engine/url',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/path',
    'recipe_engine/platform',
    'recipe_engine/properties',
    'recipe_engine/step',
]

PROPERTIES = {
    'version': Property(kind=str, help='SDK version', default='1.1.92.1')
}

# These target spellings are used by Vulkan SDK.
PLATFORMS_TO_TARGETS = {
    'linux-amd64': 'linux-x86_64',
    'mac-amd64': 'macos',
}
PLATFORMS = PLATFORMS_TO_TARGETS.keys()

URL_TEMPLATE = 'https://sdk.lunarg.com/sdk/download/{0}/{1}/vulkansdk-{2}-{0}.tar.gz'


def RunSteps(api, version):
  for platform in PLATFORMS:
    with api.step.nest(platform):
      url = URL_TEMPLATE.format(version,
                                platform.split('-')[0],
                                PLATFORMS_TO_TARGETS[platform])
      sdk_tarball = api.path['start_dir'].join('vulkansdk-%s.tar.gz' % platform)
      api.url.get_file(url, sdk_tarball, step_name='fetch sdk')
      sdk_path = api.path['start_dir'].join('vulkansdk-%s' % platform)
      api.archive.extract('extract sdk', sdk_tarball, sdk_path)

      cipd_pkg_name = 'fuchsia/third_party/vulkansdk/%s' % platform
      pkg_dir = sdk_path.join({
          'linux-amd64': version,
          'mac-amd64': 'vulkansdk-macos-' + version,
      }[platform])
      pkg_def = api.cipd.PackageDefinition(
          package_name=cipd_pkg_name, package_root=pkg_dir, install_mode='copy')
      pkg_def.add_dir(pkg_dir)
      pkg_def.add_version_file('.versions/vulkansdk.cipd_version')

      cipd_pkg_file = api.path['cleanup'].join(platform + '.cipd')
      api.cipd.build_from_pkg(
          pkg_def=pkg_def,
          output_package=cipd_pkg_file,
      )

      cipd_pins = api.cipd.search(cipd_pkg_name, 'version:' + version)
      if cipd_pins:
        api.step('Package is up-to-date', cmd=None)
        continue

      cipd_pin = api.cipd.register(
          package_name=cipd_pkg_name,
          package_path=cipd_pkg_file,
          refs=['latest'],
          tags={
              'version': version,
          },
      )


def GenTests(api):
  version = '1.2.30.4'
  cipd_search_step_data = []
  for platform in PLATFORMS:
    pkg_name = 'fuchsia/third_party/vulkansdk/' + platform
    cipd_search_step_data.append(
        api.step_data(
            platform + '.cipd search ' + pkg_name + ' version:' + version,
            api.cipd.example_search(pkg_name + platform, [])))
  yield (api.test('existing') + api.properties(version=version) +
         reduce(lambda a, b: a + b, cipd_search_step_data))
  yield (api.test('new') + api.properties(version=version))
