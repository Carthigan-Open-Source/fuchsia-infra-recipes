# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia.utils import cached_property


# Service account used to obtain OAuth for accessing Android build service.
# We use LUCI Auth Impersonation go/luci-authorization#service-accounts-impersonation
# to get authentication for accessing Android build API. This allows us to keep
# separate Cloud projects for using different Google Cloud APIs.
_service_account = (
    "aemu-artifact-mover@fuchsia-cloud-api-for-test.iam.gserviceaccount.com"
)

# Auth scope used with luci-auth. Note that we need the additional scope
# "https://www.googleapis.com/auth/androidbuild.internal" in order to access
# Android build service.
_scopes = [
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/firebase",
    "https://www.googleapis.com/auth/gerritcodereview",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/androidbuild.internal",
]


class AEMUDownloaderAPI(recipe_api.RecipeApi):
    """APIs for running aemu_downloader."""

    def get_latest_build_id(self, step_name, **kwargs):
        """Runs aemu_downloader tool to get the latest Android build ID
        where all targets we use has been built successfully.

        We currently check for Android build targets:

        - sdk_tools_linux
        - sdk_tools_mac
        - aarch64_sdk_tools_linux
        - aarch64_sdk_tools_mac

        Args:
            step_name (str): Name of the step.
            kwargs (dict): Passed to self.m.step.
        """
        args = [
            self._luci_auth,
            "context",
            "-scopes",
            " ".join(_scopes),
            "-act-as-service-account",
            _service_account,
            "--",
            self._aemu_downloader_tool,
            "-find_bid",
        ]
        step = self._run(step_name, args, **kwargs)
        return step

    def download(self, step_name, android_build_id, output_root, **kwargs):
        """Runs aemu_downloader to download artifacts from a specified Android build ID.

        Args:
            step_name (str): Name of the step.
            android_build_id (str): Android build id to use for artifact download.
            output_root (Path): Path root to store downloaded artifacts.
            kwargs (dict): Passed to self.m.step.
        """
        args = [
            self._luci_auth,
            "context",
            "-scopes",
            " ".join(_scopes),
            "-act-as-service-account",
            _service_account,
            "--",
            self._aemu_downloader_tool,
            "-bid",
            android_build_id,
            "-output",
            output_root,
        ]
        step = self._run(step_name, args, **kwargs)
        return step

    @cached_property
    def _aemu_downloader_tool(self):
        return self.m.ensure_tool(
            "aemu", self.resource("aemu_downloader/tool_manifest.json")
        )

    @cached_property
    def _luci_auth(self):
        return self.m.ensure_tool(
            "luci-auth", self.resource("luci_auth/tool_manifest.json")
        )

    def _run(self, step_name, args, **kwargs):
        return self.m.step(step_name, args, **kwargs)
