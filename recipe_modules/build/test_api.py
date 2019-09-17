# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_test_api


class FuchsiaBuildTestApi(recipe_test_api.RecipeTestApi):

  def test(self,
           name,
           target='x64',
           variants=(),
           build_type='debug',
           product='products/core.gni',
           board='boards/x64.gni',
           tryjob=False,
           properties=None,
           create_shards=True,
           test_deps=None):
    """Returns a test case appropriate for yielding from GenTests().

    Provides default property values for the common cases.

    Args:
      name: Test name.
      target (str): A build target (e.g., 'x64' or 'arm64').
      build_type (str): A build type (e.g., 'debug' or 'release')
      variants (sequence[str]): Variant selectors to pass to GN.
      packages (sequence[str]): A sequence of packages to pass to GN to build
      product (str): A product to pass to GN to build.
      board (str): A board to pass to GN to build.
      properties (dict): A dict of properties to override for this test.
      test_deps (sequence[str]|None): Test dependency paths.

    Returns:
      TestData object.
    """

    final_properties = {
        'target': target,
        'variants': variants,
        'build_type': build_type,
        'product': product,
        'board': board,
    }
    # Provided properties override the defaults.
    properties = properties or {}
    final_properties.update(properties)

    # Assemble the return value.
    ret = super(FuchsiaBuildTestApi, self).test(name)

    # Add buildbucket properties
    if tryjob:
      ret += self.m.buildbucket.try_build(
          project='fuchsia',
          git_repo='https://fuchsia.googlesource.com/fuchsia',
      )
    else:
      final_properties['gcs_bucket'] = '###fuchsia-build###'
      ret += self.m.buildbucket.ci_build(
          project='fuchsia',
          git_repo='https://fuchsia.googlesource.com/fuchsia',
      )

    ret += self.m.properties(**final_properties)

    if create_shards:
      ret += self.create_shards_step_data(shards=[
          self.m.testsharder.shard(
              name='Vim2',
              tests=[
                  self.m.testsharder.test(
                      name='test',
                      install_path='/path/to/test',
                      os='linux',
                      deps=test_deps,
                  )
              ],
              dimensions=dict(device_type='Khadas Vim2 Max'),
          ),
      ])
    return ret

  def mock_image_manifest(self):
    """Returns a mock image manifest.

    Args:
      arch (str): The target architecture of the build.
    """
    return self.m.json.output([{
        'name': 'zircon-a',
        'type': 'zbi',
        'path': 'fuchsia.zbi',
        'bootserver_pave': ['--boot', '--zircona'],
    }, {
        'name': 'storage-full',
        'type': 'blk',
        'path': 'fvm.blk',
    }, {
        'name': 'storage-sparse',
        'type': 'blk',
        'path': 'fvm.sparse.blk',
        'bootserver_pave': ['--fvm'],
    }, {
        'name': 'qemu-kernel',
        'type': 'bin',
        'path': '../default.zircon/boot.bin',
    }, {
        'name': 'efi',
        'type': 'blk',
        'path': 'fuchsia.esp.blk',
        'bootserver_pave': ['--efi'],
    }, {
        'name': 'netboot',
        'type': 'zbi',
        'path': 'netboot.zbi',
        'bootserver_netboot': ['--boot'],
    }, {
        'name': 'archive',
        'path': 'build-archive.tgz',
        'type': 'tgz',
    }, {
        'name': 'archive',
        'path': 'build-archive.zip',
        'type': 'zip',
    }, {
        'name': 'qemu-kernel',
        'path': '../default.zircon/multiboot.bin',
        'type': 'kernel'
    }, {
        'name': 'symbol-archive',
        'path': 'symbol-archive.tgz',
        'type': 'tgz',
    }])

  def mock_zedboot_image_manifest(self):
    """Returns a mock zedboot image manifest."""
    return self.m.json.output([{
        'name': 'zircon-r',
        'type': 'zbi',
        'path': 'zircon-r.zbi',
        'bootserver_pave': ['--zircon-r'],
    }])

  def mock_test_spec_manifest(self):
    """Returns a mock manifest of test specs in a build."""
    return self.m.json.output([
        {
            'test': {
                'name': '//public/lib/foo:foo_tests',
                'install_path': 'path/on/disk/to/test',
                'os': 'linux',
            }
        },
        {
            'test': {
                'name': '//lib/bar:bar_unittests',
                'install_path': 'path/on/fuchsia/to/test',
                'os': 'fuchsia',
            }
        },
    ])

  def mock_tool_paths_manifest(self):
    return self.m.json.output([
        {
            'cpu': 'x64',
            'label': '//tools/foo:foo_tool',
            'name': 'foo',
            'path': 'path/to/foo_tool',
        },
        {
            'cpu': 'x64',
            'label': '//tools/bar:bar_tool',
            'name': 'bar',
            'path': 'path/to/bar_tool',
        },
        {
            'cpu':
                'x64',
            'label':
                '//tools/llvm-symbolizer',
            'name':
                'llvm-symbolizer',
            'path':
                '../../prebuilt/third_party/clang/linux-x64/bin/llvm-symbolizer',
        },
        {
            'cpu':
                'x64',
            'label':
                '//tools/llvm-profdata',
            'name':
                'llvm-profdata',
            'path':
                '../../prebuilt/third_party/clang/linux-x64/bin/llvm-profdata',
        },
        {
            'cpu': 'x64',
            'label': '//tools/llvm-cov',
            'name': 'llvm-cov',
            'path': '../../prebuilt/third_party/clang/linux-x64/bin/llvm-cov',
        },
        {
            'cpu': 'x64',
            'label': '//tools/ninja',
            'name': 'ninja',
            'path': '../../prebuilt/third_party/ninja/linux-x64/ninja',
        },
        {
            'cpu': 'x64',
            'label': '//tools/clang-doc',
            'name': 'clang-doc',
            'path': '../../prebuilt/third_party/clang/linux-x64/bin/clang-doc',
        },
        {
            'cpu':
                'x64',
            'label':
                '//tools/clang-format',
            'name':
                'clang-format',
            'path':
                '../../prebuilt/third_party/clang/linux-x64/bin/clang-format'
        },
        {
            'cpu': 'x64',
            'label': '//tools/clang-tidy',
            'name': 'clang-tidy',
            'path': '../../prebuilt/third_party/clang/linux-x64/bin/clang-tidy'
        },
        {
            'cpu':
                'x64',
            'label':
                '//tools/fidl:fidl-lint',
            'name':
                'fidl-lint',
            'path':
                '../default.zircon/host-x64-linux-clang/obj/tools/fidl/fidl-lint.debug'
        },
        {
            'cpu': 'x64',
            'label': '//tools/minfs',
            'name': 'minfs',
            'path': '../default.zircon/tools/minfs',
        },
        {
            'cpu': 'x64',
            'label': '//tools/fvm',
            'name': 'fvm',
            'path': '../default.zircon/tools/fvm',
        },
        {
            'cpu': 'x64',
            'label': '//tools/zbi',
            'name': 'zbi',
            'path': '../default.zircon/tools/zbi',
        },
        {
            'cpu': 'x64',
            'label': '//tools/symbolize',
            'name': 'symbolize',
            'path': 'host_x64/symbolize'
        },
        {
            'cpu': 'x64',
            'label': '//tools/ninjatrace',
            'name': 'ninjatrace',
            'path': 'host_x64/ninjatrace'
        },
        {
            'cpu': 'x64',
            'label': '//tools/covargs',
            'name': 'covargs',
            'path': 'host_x64/covargs'
        },
        {
            'cpu': 'x64',
            'label': '//tools/testsharder',
            'name': 'testsharder',
            'path': 'host_x64/testsharder'
        },
        {
            'cpu': 'x64',
            'label': '//tools/botanist',
            'name': 'botanist',
            'path': 'host_x64/botanist'
        },
        {
            'cpu': 'x64',
            'label': '//tools/testrunner',
            'name': 'testrunner',
            'path': 'host_x64/testrunner'
        },
        {
            'cpu': 'arm64',
            'label': '//tools/botanist(arm64)',
            'name': 'botanist',
            'path': 'host_arm64/botanist'
        },
        {
            'cpu': 'arm64',
            'label': '//tools/testrunner(arm64)',
            'name': 'testrunner',
            'path': 'host_arm64/testrunner'
        },
        {
            'cpu': 'x64',
            'label': '//tools/size_checker',
            'name': 'size_checker',
            'path': 'host_x64/size_checker',
        },
    ])

  def mock_zircon_instructions(self):
    """Returns a mock zircon.json file."""
    return self.m.json.output({
        'dir': '../default.zircon',
        'targets': ['legacy-host_tests', 'manifest-$cpu'],
    })

  def create_shards_step_data(self, shards):
    """Returns mock step data for test shards.

    This should be used by any test which calls api.fuchsia.test*() and expects
    to shard tests.

    Args:
      shards (seq[api.testsharder.Shard]): A set of example shards which should
        be used as step data for the result of invoking the testsharder.

    Returns:
      RecipeTestApi.step_data for the extract_results step.
    """
    return self.m.testsharder.execute(
        step_name='create test shards', shards=shards)

  def mock_zbi_test(self, target):
    return {
        'cpu': target,
        'name': 'zbi-test-{}'.format(target),
        'type': 'zbi',
        'success_string': 'purple monkey dishwasher',
        'path': '../default.zircon/zbi-test-{}.zbi'.format(target),
    }
