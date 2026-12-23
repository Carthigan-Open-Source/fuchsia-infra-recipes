# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""The `macos_sdk` module provides safe functions to access a semi-hermetic XCode
installation.

Available only to Google-run bots.
"""

from __future__ import annotations

import contextlib
import datetime
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING, Any, cast

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.macos_sdk.properties import InputProperties

if TYPE_CHECKING:
    from . import DEPS

# Map OSX to default XCode versions. Recipes can override
# this value by setting macos_sdk.version.
# TODO(b/283993030): We should compress the Mac OSX versions
# to one.
DEFAULT_MAC_OS_SDK_VERSIONS = [
    ("10.15.4", "12d4e"),
    ("11.3", "13c100"),
    ("13.5", "15c500b"),
    ("15.3", "16f6"),
    ("15.6", "17c52"),
]
MAC_TOOLCHAIN_CIPD_PACKAGE = "infra/tools/mac_toolchain/${platform}"
# Version from https://source.chromium.org/chromium/chromium/tools/build/+/main:recipes/recipe_modules/chromium/config.py;l=239;drc=7a3384f0fe5e3512d53a9eda3dde007ff5fc52b7
MAC_TOOLCHAIN_CIPD_VERSION = "git_revision:07e67ff89ff11ed0e3071867ed6bb49319a91b05"


class MacOSSDKApi(recipe_api.RecipeApi):
    """API for using OS X SDK distributed via CIPD."""

    m: DEPS

    def __init__(self, props: InputProperties, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        self._sdk_dir: str | config_types.Path = props.sdk_dir
        self._sdk_version = props.version
        self._cipd_package = props.cipd_package or MAC_TOOLCHAIN_CIPD_PACKAGE
        self._cipd_version = props.cipd_version or MAC_TOOLCHAIN_CIPD_VERSION

        self._sysroot: config_types.Path | None = None
        self._mac_toolchain: config_types.Path | None = None

        # Whether the XCode SDK environment is currently set up. Read and
        # modified only by __call__.
        self._enabled = False

    @property
    def sdk_dir(self) -> str | config_types.Path:
        assert self._sdk_dir
        return self._sdk_dir

    @property
    def sysroot(self) -> config_types.Path:
        assert self._sysroot
        return self._sysroot

    @contextlib.contextmanager
    def __call__(
        self,
        kind: str = "mac",
        additional_sdks: Iterable[tuple[str, str]] | None = None,
    ) -> Iterator[None]:
        """Sets up the XCode SDK environment.

        This call is a no-op on non-Mac platforms.

        This will deploy the helper tool and the XCode.app bundle at
        `[START_DIR]/cache/macos_sdk`.

        To avoid machines rebuilding these on every run, set up a named cache in
        your cr-buildbucket.cfg file like:

            caches: {
              # Cache for mac_toolchain tool and XCode.app
              name: "macos_sdk"
              path: "macos_sdk"
            }

        If you have builders which e.g. use a non-current SDK, you can give them
        a uniquely named cache:

            caches: {
              # Cache for N-1 version mac_toolchain tool and XCode.app
              name: "macos_sdk_old"
              path: "macos_sdk"
            }

        Usage:
          with api.macos_sdk():
            # sdk with mac build bits

        Args:
          kind (str): A type of SDK to install, can be mac or ios (default: mac).
          additional_sdks (List(tuple)): A list of (sdk_version, xcode_version)
            where xcode_version contains the sdk_version to be installed in the
            selected XCode.

        Raises:
          StepFailure or InfraFailure.
        """
        # No need to do anything if we're not running on a Mac, or if we're
        # already running in a macos_sdk context.
        if not self.m.platform.is_mac or self._enabled:
            yield
            return
        self._enabled = True
        if not self._sdk_version:
            find_os = self.m.step(
                "find macOS version",
                ["sw_vers", "-productVersion"],
                stdout=self.m.raw_io.output_text(),
                step_test_data=(
                    lambda: cast(
                        recipe_test_api.RecipeTestApi, self.m.raw_io.test_api
                    ).stream_output_text("14.4")
                ),
            )
            current_os = self.m.version.parse(find_os.stdout.strip())
            for target_os, xcode in reversed(DEFAULT_MAC_OS_SDK_VERSIONS):
                if current_os >= self.m.version.parse(target_os):
                    self._sdk_version = xcode
                    break
            if not self._sdk_version:
                raise self.m.step.InfraFailure(
                    f"Unable to find an XCode version for {current_os}."
                )
        self._sdk_version = self._sdk_version.lower()

        try:
            with contextlib.ExitStack() as stack:
                stack.enter_context(self.m.context(infra_steps=True))
                stack.enter_context(
                    self.m.step.nest(f"ensure XCode {self._sdk_version}")
                )
                stack.enter_context(self.m.time.timeout(datetime.timedelta(minutes=30)))

                cache_dir = self.m.path.cache_dir / "macos_sdk"
                if not self._mac_toolchain:
                    self._mac_toolchain = self.m.cipd.ensure_tool(
                        self._cipd_package, self._cipd_version
                    )
                if not self._sdk_dir:
                    self._sdk_dir = self._ensure_xcode(
                        kind, self._sdk_version, cache_dir
                    )
                for sdk_version, xcode_version in additional_sdks or []:
                    self._ensure_sdk(kind, sdk_version, xcode_version, cache_dir)
                self.m.step(
                    f"select XCode {self._sdk_version}",
                    ["sudo", "xcode-select", "--switch", self._sdk_dir],
                )
                assert self._sysroot is None
                self._sysroot = self._get_sysroot()
            yield
        finally:
            self._enabled = False
            if not self.m.runtime.in_global_shutdown:
                self.m.step(
                    "reset XCode", ["sudo", "xcode-select", "--reset"], infra_step=True
                )
                self._sysroot = None

    def _ensure_xcode(
        self, kind: str, version: str, directory: config_types.Path
    ) -> config_types.Path:
        """Ensures the MacOS SDK packages are installed.

        Args:
          kind (str): A type of SDK to install, can be mac or ios.
          version (str): The XCode version to install.
          directory (str): The directory to install XCode into.

        Returns:
          Path to the installed XCode bundle.
        """
        assert kind in ("mac", "ios"), "invalid kind"
        assert self._mac_toolchain is not None
        sdk_dir = directory / "XCode.app"
        self.m.step(
            f"install XCode {version}",
            [
                self._mac_toolchain,
                "install",
                "-kind",
                kind,
                "-xcode-version",
                version,
                "-output-dir",
                sdk_dir,
            ],
        )
        return sdk_dir

    def _ensure_sdk(
        self,
        kind: str,
        sdk_version: str,
        xcode_version: str,
        cache_dir: config_types.Path,
    ) -> None:
        """Ensures SDK package is installed.

        Args:
          kind (str): A type of SDK to install, can be mac or ios.
          sdk_version (str): The SDK to install.
          xcode_version (str): The XCode version that contains the SDK.
          cache_dir (str): The directory to install XCode into.
        """
        xcode_dir = cache_dir / xcode_version
        sdk_path_part = [
            "Contents",
            "Developer",
            "Platforms",
            "MacOSX.platform",
            "Developer",
            "SDKs",
        ]
        sdk_path = cache_dir.joinpath("XCode.app", *sdk_path_part).joinpath(sdk_version)
        if not self.m.path.exists(sdk_path):
            self._ensure_xcode(kind, xcode_version, xcode_dir)
            self.m.file.symlink(
                f"install {sdk_version}",
                xcode_dir.joinpath("XCode.app", *sdk_path_part).joinpath("MacOSX.sdk"),
                sdk_path,
            )

    def _get_sysroot(self) -> config_types.Path:
        step = self.m.step(
            "xcrun",
            [
                "xcrun",
                "--sdk",
                "macosx",
                "--show-sdk-path",
            ],
            stdout=self.m.raw_io.output_text(
                name="sdk-path",
                add_output_log=True,
            ),
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.raw_io.test_api
            ).stream_output_text(str(self.m.path.start_dir / "xcode")),
        )
        return self.m.path.cast_to_path(step.stdout.strip())
