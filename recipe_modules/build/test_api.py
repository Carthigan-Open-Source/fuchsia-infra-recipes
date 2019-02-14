# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_test_api


class FuchsiaBuildTestApi(recipe_test_api.RecipeTestApi):

  def test(self, name, properties={}):
    """Returns a test case appropriate for yielding from GenTests().

    Provides default property values for the common cases.

    Args:
      name: Test name.
      gcs_bucket: A gcs_bucket to upload result
      properties: A required dict of properties to override for this test.

    Returns:
      TestData object.
    """
    project = properties.get('project', 'topaz')

    final_properties = dict(
        target='x64',
        packages=['%s/packages/default' % project],
    )

    # Provided properties override the defaults.
    final_properties.update(properties)

    # Assemble the return value.
    ret = super(FuchsiaBuildTestApi, self).test(name)

    ret += self.m.properties(**final_properties)

    # Add buildbucket properties
    git_repo = "https://fuchsia.googlesource.com/" + project
    ret += self.m.buildbucket.ci_build(project=project, git_repo=git_repo)

    return ret

  def mock_image_manifest(self, arch):
    """Returns a mock image manifest.

    Args:
      arch (str): The target architecture of the build.
    """
    return self.m.json.output(
        [{
            'name': 'zircon-a',
            'type': 'zbi',
            'path': 'fuchsia.zbi',
            "bootserver_pave": ["--boot", "--zircona"],
        }, {
            'name': 'storage-full',
            'type': 'blk',
            'path': 'fvm.blk',
        },
         {
             'name': 'storage-sparse',
             'type': 'blk',
             'path': 'fvm.sparse.blk',
             "bootserver_pave": ["--fvm"],
         },
         {
             'name': 'qemu-kernel',
             'type': 'bin',
             'path': '../build-zircon/build-%s/boot.bin' % arch,
         },
         {
             'name': 'efi',
             'type': 'blk',
             'path': 'fuchsia.esp.blk',
             'bootserver_pave': ['--efi'],
         },
         {
             'name': 'netboot',
             'type': 'zbi',
             'path': 'netboot.zbi',
             'bootserver_netboot': ['--boot'],
         }, {
             "name": "archive",
             "path": "build-archive.tgz",
             "type": "tgz",
         }, {
             "name": "archive",
             "path": "build-archive.zip",
             "type": "zip",
         },
         {
             "name": "symbol-archive",
             "path": "symbol-archive.tgz",
             "type": "tgz",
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
                'location': 'path/on/disk/to/test',
                'os': 'linux',
            }
        },
        {
            'test': {
                'name': '//lib/bar:bar_unittests',
                'location': 'path/on/fuchsia/to/test',
                'os': 'fuchsia',
            }
        },
    ])

  def mock_build_result_dict(self):
    """Returns a dict representing a FuchsiaBuildResults object."""
    return self.m.json.output({
        'zircon_build_dir': 'zircon/build/dir',
        'fuchsia_build_dir': 'fuchsia/build/dir',
        'target': 'x64',
        'images': {},
        'archives': {'a':'b'},
        'checkout_root': 'checkout/root',
        'fvm_size': 100,
        'board': 'board.gni',
        'product': 'product.gni',
    })

