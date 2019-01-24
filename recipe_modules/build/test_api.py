# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_test_api


class FuchsiaBuildTestApi(recipe_test_api.RecipeTestApi):

  def mock_image_manifest(self, arch):
    """Returns a mock image manifest.

    Args:
      arch (str): The target architecture of the build.
    """
    return self.m.json.output([
        {
            'name': 'zircon-a',
            'type': 'zbi',
            'path': 'fuchsia.zbi',
            "bootserver_pave": ["--boot", "--zircona"],
        },
        {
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
        },
        {
          "name": "archive",
          "path": "build-archive.tgz",
          "type": "tgz",
        },
        {
          "name": "archive",
          "path": "build-archive.zip",
          "type": "zip",
        },
        {
          "name": "symbol-archive",
          "path": "symbol-archive.tgz",
          "type": "tgz",
        }

    ])

  def mock_zedboot_image_manifest(self):
    """Returns a mock zedboot image manifest."""
    return self.m.json.output([
        {
            'name': 'zircon-r',
            'type': 'zbi',
            'path': 'zircon-r.zbi',
            'bootserver_pave': ['--zircon-r'],
        }
    ])