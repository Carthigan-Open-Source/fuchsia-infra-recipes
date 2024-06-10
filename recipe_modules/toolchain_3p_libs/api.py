# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from functools import cached_property

from recipe_engine import recipe_api

from .boringssl import BoringSSL
from .curl import Curl
from .cpp_httplib import Cpp_HttpLib
from .libxml2 import Libxml2
from .zlib import Zlib
from .zstd import Zstd

# TODO(haowei): Implement support for mac and win


class Toolchain3PLibsApi(recipe_api.RecipeApi):
    """APIs for building common libraries
    which use cmake build systems"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._toolchain_dir = None
        self._sysroot_dir = None
        self._manifest = None
        self._compiler_wrapper = None

    def set_toolchain_dir(self, toolchain_dir):
        self._toolchain_dir = toolchain_dir

    def set_sysroot_dir(self, sysroot_dir):
        self._sysroot_dir = sysroot_dir

    def set_source_manifest(self, manifest):
        self._manifest = manifest

    def set_compiler_wrapper(self, compiler_wrapper):
        self._compiler_wrapper = compiler_wrapper

    @cached_property
    def toolchain_dir(self):
        if not self._toolchain_dir:
            with self.m.step.nest("ensure clang"):
                cipd_dir = self.m.path.start_dir.joinpath("cipd")
                pkgs = self.m.cipd.EnsureFile()
                pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
                self.m.cipd.ensure(cipd_dir, pkgs)
                self._toolchain_dir = cipd_dir
        return self._toolchain_dir

    @cached_property
    def sysroot_dir(self):
        if not self._sysroot_dir:
            with self.m.step.nest("ensure sysroot"):
                cipd_dir = self.m.path.start_dir.joinpath("cipd")
                pkgs = self.m.cipd.EnsureFile()
                pkgs.add_package(
                    "fuchsia/third_party/sysroot/linux", "integration", "linux"
                )
                self.m.cipd.ensure(cipd_dir, pkgs)
                self._sysroot_dir = cipd_dir.joinpath("linux")
        return self._sysroot_dir

    @cached_property
    def boringssl(self):
        return BoringSSL(instance=self)

    @cached_property
    def cpp_httplib(self):
        return Cpp_HttpLib(instance=self)

    @cached_property
    def curl(self):
        return Curl(instance=self)

    @cached_property
    def libxml2(self):
        return Libxml2(instance=self)

    @cached_property
    def zlib(self):
        return Zlib(instance=self)

    @cached_property
    def zstd(self):
        return Zstd(instance=self)
