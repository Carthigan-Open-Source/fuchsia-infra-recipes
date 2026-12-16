# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api

if TYPE_CHECKING:
    from . import DEPS


# TODO(fxbug.dev/122100): Consider deleting this dedicated module since this is
# now only a very thin wrapper around the checkout and cmake.build_with_ninja().
class ZstdApi(recipe_api.RecipeApi):
    """APIs for building zstd."""

    m: DEPS

    def build(
        self, cmake_extra_args: Sequence[str] = (), **kwargs: Any
    ) -> config_types.Path | None:
        """
        Build zstd.

        Args:
            kwargs: Passed through to api.cmake.build_with_ninja().

        Returns:
            Path: zstd install path.
        """
        return self.m.cmake.build_with_ninja(
            src_dir=self.checkout / "build" / "cmake",
            build_type="Release",
            extra_args=cmake_extra_args,
            **kwargs,
        )

    @cached_property
    def checkout(self) -> config_types.Path:
        """Checkout zstd."""
        checkout_dir, _ = self.m.git_checkout(
            "https://fuchsia.googlesource.com/third_party/zstd",
            # It's a good idea to keep this matching the revision used in
            # integration/fuchsia/third_party/flower, which tends to track the
            # latest stable version.
            revision="f8745da6ff1ad1e7bab384bd1f9d742439278e99",
            tags=False,
        )
        return checkout_dir
