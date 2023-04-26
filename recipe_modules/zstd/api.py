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
        build_dir=None,
        install_dir=None,
    ):
        """
        Build zstd.

        Args:
            args (seq(str)): Args to pass to cmake.

        Returns:
            Path: zstd install path.
        """

        build_dir = build_dir or self.m.path.mkdtemp(prefix="zstd_build")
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

        install_dir = install_dir or self.m.path.mkdtemp(prefix="zstd_install")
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
            # It's a good idea to keep this matching the revision used in
            # integration/fuchsia/third_party/flower, which tends to track the
            # latest stable version.
            revision="63779c798237346c2b245c546c40b72a5a5913fe",
            tags=False,
        )
        return checkout_dir
