# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from functools import cached_property

from recipe_engine import recipe_api


class ZlibApi(recipe_api.RecipeApi):
    """APIs for building zlib."""

    def build(
        self,
        cmake_path,
        args,
        ninja_jobs=None,
    ):
        """
        Build zlib.

        Args:
            cmake_path (Path): Path to cmake.
            args (seq(str)): Args to pass to cmake.
            ninja_jobs (int): Ninja jobs. Defaults to `api.platform.cpu_count`.

        Returns:
            Path: zlib install path.
        """
        with self.m.context(cwd=self.m.path.mkdtemp(prefix="zlib_build")):
            # TODO(fxbug.dev/122173): Use cmake module.
            self.m.step(
                "configure",
                [
                    cmake_path,
                    "-DCMAKE_BUILD_TYPE=Release",
                    # TODO(fxbug.dev/117101): As of
                    # https://reviews.llvm.org/D135402, undefined symbols will
                    # be flagged as errors. Namely, gz_intmax is undefined in
                    # zlib. For now, we can disable this error to replicate the
                    # previous builder state.
                    "-DCMAKE_SHARED_LINKER_FLAGS=-Wl,--undefined-version",
                    *args,
                    self.checkout,
                ],
            )

            self.m.ninja(
                "build",
                [f"-j{ninja_jobs or self.m.platform.cpu_count}"],
            )

            install_dir = self.m.path.mkdtemp(prefix="zlib_install")
            with self.m.context(env={"DESTDIR": install_dir}):
                self.m.ninja("install", ["install"])

        return install_dir

    @cached_property
    def checkout(self):
        """Checkout zlib."""
        checkout_dir, _ = self.m.git_checkout(
            "https://fuchsia.googlesource.com/third_party/zlib",
            revision="refs/tags/v1.2.11",
        )
        return checkout_dir
