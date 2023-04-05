# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from functools import cached_property

from recipe_engine import recipe_api


class ZstdApi(recipe_api.RecipeApi):
    """APIs for building zstd."""

    def build(
        self,
        args,
        ninja_jobs=None,
    ):
        """
        Build zstd.

        Args:
            args (seq(str)): Args to pass to cmake.

        Returns:
            Path: zstd install path.
        """

        build_dir = self.m.path.mkdtemp(prefix="zstd_build")
        self.m.cmake(
            step_name="configure",
            src_dir=self.checkout.join("build", "cmake"),
            build_dir=build_dir,
            build_type="Release",
            extra_args=[
                *args,
            ],
        )

        self.m.ninja(
            "build",
            build_dir=build_dir,
            ninja_jobs=ninja_jobs or self.m.platform.cpu_count,
        )

        install_dir = self.m.path.mkdtemp(prefix="zstd_install")
        with self.m.context(env={"DESTDIR": install_dir}):
            self.m.ninja(
                "install",
                ["install"],
                build_dir=build_dir,
            )

        return install_dir

    @cached_property
    def checkout(self):
        """Checkout zstd."""
        checkout_dir, _ = self.m.git_checkout(
            "https://fuchsia.googlesource.com/third_party/zstd",
            revision="e47e674cd09583ff0503f0f6defd6d23d8b718d3",
            tags=False,
        )
        return checkout_dir
