# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING

from recipe_engine import recipe_api

if TYPE_CHECKING:
    from . import DEPS

PLATFORM_TO_TRIPLE = {
    "fuchsia-amd64": "x86_64-fuchsia",
    "fuchsia-arm64": "aarch64-fuchsia",
    "linux-amd64": "x86_64-linux-gnu",
    "linux-arm64": "aarch64-linux-gnu",
    "linux-riscv64": "riscv64-linux-gnu",
    "mac-amd64": "x86_64-apple-darwin",
    "mac-arm64": "arm64-apple-darwin",
    "windows-amd64": "x86_64-pc-windows-msvc",
    "windows-arm64": "aarch64-pc-windows-msvc",
}

TRIPLE_TO_PLATFORM = {
    "x86_64-fuchsia": "fuchsia-amd64",
    "x86_64-unknown-fuchsia": "fuchsia-amd64",
    "aarch64-fuchsia": "fuchsia-arm64",
    "aarch64-unknown-fuchsia": "fuchsia-arm64",
    "x86_64-linux-gnu": "linux-amd64",
    "x86_64-unknown-linux-gnu": "linux-amd64",
    "aarch64-linux-gnu": "linux-arm64",
    "aarch64-unknown-linux-gnu": "linux-arm64",
    "x86_64-apple-darwin": "mac-amd64",
    "arm64-apple-darwin": "mac-arm64",
    "x86_64-pc-windows-msvc": "windows-amd64",
    "aarch64-pc-windows-msvc": "windows-arm64",
    "riscv64-linux-gnu": "linux-riscv64",
    "riscv64-unknown-linux-gnu": "linux-riscv64",
}

OS_TO_NAME = {
    "fuchsia": "fuchsia",
    "linux": "linux",
    "mac": "mac",
    "windows": "win",
}


class Platform:
    def __init__(self, api: DEPS, os: str, arch: str) -> None:
        self._api = api
        self._os = os
        self._arch = arch

    @property
    def is_win(self) -> bool:
        """Returns True iff the target platform is Windows."""
        return self.os == "windows"

    @property
    def is_mac(self) -> bool:
        """Returns True iff the target platform is macOS."""
        return self.os == "mac"

    @property
    def is_linux(self) -> bool:
        """Returns True iff the target platform is Linux."""
        return self.os == "linux"

    @property
    def is_fuchsia(self) -> bool:
        """Returns True iff the target platform is Fuchsia."""
        return self.os == "fuchsia"

    @property
    def is_host(self) -> bool:
        """Returns True iff the target platform is host."""
        return self == self._api.platform_util.host

    @property
    def os(self) -> str:
        """Returns the target os name which will be in:
        * windows
        * mac
        * linux
        """
        return self._os

    @property
    def arch(self) -> str:
        """Returns the target CPU architecture."""
        return self._arch

    @property
    def platform(self) -> str:
        """Returns the target platform in the <os>-<arch> format."""
        return f"{self.os}-{self.arch}"

    @property
    def triple(self) -> str:
        """Returns the target triple."""
        return PLATFORM_TO_TRIPLE[self.platform]

    @property
    def normalized_platform_name(self) -> str:
        """Returns the platform name, which matches the sys.platform values."""
        return OS_TO_NAME[self.os]

    def __str__(self) -> str:
        return self.platform

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Platform):
            return self._os == other._os and self._arch == other._arch
        elif isinstance(other, str):
            return self.platform == other
        return False

    def __ne__(self, other: object) -> bool:
        return not self.__eq__(other)


class PlatformUtilApi(recipe_api.RecipeApi):
    m: DEPS

    def platform(self, name: str) -> Platform:
        return Platform(self.m, *name.split("-", 2))

    def platform_from_triple(self, triple: str) -> Platform:
        return Platform(self.m, *TRIPLE_TO_PLATFORM[triple].split("-", 2))

    @property
    def host(self) -> Platform:
        return Platform(
            self.m,
            self.m.platform.name.replace("win", "windows"),
            {"intel": {32: "386", 64: "amd64"}, "arm": {32: "armv6", 64: "arm64"}}[
                self.m.platform.arch
            ][self.m.platform.bits],
        )
