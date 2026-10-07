# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api

from RECIPE_MODULES.fuchsia import platform_util as platform_util_module

if TYPE_CHECKING:
    from . import DEPS


# TODO(fxbug.dev/122100): Consider deleting this dedicated module since this is
# now only a very thin wrapper around the checkout and cmake.build_with_ninja().
class ZlibApi(recipe_api.RecipeApi):
    """APIs for building zlib."""

    m: DEPS

    def build(
        self,
        platform: platform_util_module.Platform,
        cmake_extra_args: Sequence[str] = (),
        **kwargs: Any,
    ) -> config_types.Path | None:
        """
        Build zlib.

        Args:
            platform (api.platform_util.Platform): Target platform.
            kwargs: Passed through to api.cmake.build_with_ninja().

        Returns:
            Path: zlib install path.
        """
        cmake_extra_args = cmake_extra_args or []
        if platform.is_linux or platform.is_fuchsia:
            # TODO(fxbug.dev/117101): As of https://reviews.llvm.org/D135402,
            # undefined symbols will be flagged as errors. Namely, gz_intmax is
            # undefined in zlib. For now, we can disable this error to replicate
            # the previous builder state.
            cmake_extra_args += [
                "-DCMAKE_SHARED_LINKER_FLAGS=-Wl,--undefined-version",
            ]
        return self.m.cmake.build_with_ninja(
            src_dir=self.checkout,
            build_type="Release",
            extra_args=cmake_extra_args,
            **kwargs,
        )

    @cached_property
    def checkout(self) -> config_types.Path:
        """Checkout zlib."""
        checkout_dir, _ = self.m.git_checkout(
            "https://fuchsia.googlesource.com/third_party/zlib",
            revision="refs/tags/v1.3.1",
        )
        return checkout_dir
