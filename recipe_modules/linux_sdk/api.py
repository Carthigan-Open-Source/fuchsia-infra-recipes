# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api

if TYPE_CHECKING:
    from . import DEPS


class LinuxSDKApi(recipe_api.RecipeApi):
    """API for the Linux SDK."""

    m: DEPS

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._sysroot = None

    @property
    def sysroot(self) -> config_types.Path:
        assert self._sysroot
        return self._sysroot

    @contextmanager
    def __call__(self) -> Iterator[None]:
        """Sets up the Linux SDK environment.

        This call is a no-op on non-Linux platforms.
        """
        if not self.m.platform.is_linux:
            yield
            return

        try:
            self._sysroot = self.m.cipd_ensure(
                self.resource("cipd.ensure"),
                "fuchsia/third_party/sysroot/linux",
                executable_path="",
            )
            yield
        finally:
            self._sysroot = None
