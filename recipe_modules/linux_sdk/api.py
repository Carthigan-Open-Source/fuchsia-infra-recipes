# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api

from PB.recipe_modules.fuchsia.linux_sdk.properties import InputProperties

if TYPE_CHECKING:
    from . import DEPS


class LinuxSDKApi(recipe_api.RecipeApi):
    """API for the Linux SDK."""

    m: DEPS

    def __init__(self, props: InputProperties, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._cipd_package = props.cipd_package
        self._cipd_version = props.cipd_version
        self._sysroot: config_types.Path | None = None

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

        if bool(self._cipd_package) != bool(self._cipd_version):
            raise ValueError(
                "linux_sdk cipd_package and cipd_version must both be set or both unset"
            )

        prev_sysroot = self._sysroot
        try:
            if self._cipd_package:
                self._sysroot = self.m.cipd.ensure_tool(
                    self._cipd_package,
                    self._cipd_version,
                    executable_path="",
                )
            else:
                self._sysroot = self.m.cipd_ensure(
                    self.resource("cipd.ensure"),
                    "fuchsia/third_party/sysroot/linux",
                    executable_path="",
                )
            yield
        finally:
            self._sysroot = prev_sysroot
