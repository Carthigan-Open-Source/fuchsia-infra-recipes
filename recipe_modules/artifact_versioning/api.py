# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from recipe_engine import recipe_api

SCOPES = [
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/userinfo.email",
]


class ArtifactVersioningAPI(recipe_api.RecipeApi):
    """APIs for registering versioned assembly artifacts with an update server."""

    def register_version(
        self,
        project,
        previous_version,
        version,
        dryrun,  # pylint: disable=unused-argument
    ):
        """Registers a new release version with the update server.

        Args:
            project (string): A shared project namespace to scope this `version`
                under.
            previous_version (Optional[ReleaseVersion]): The version preceding
                this `version`.
            version (ReleaseVersion): The new version to register.
            dryrun (bool): Whether to use the preprod update server backend.
        """

        args = [
            self._artifact_versioning_tool,
            "add-version",
            "--preprod",
            # TODO(https://fxbug.dev/422540705): Enable `--prod` once we've made
            # sure the recipes interact with the update server correctly.
            # "--preprod" if dryrun else "--prod",
            "--repo",
            project,
        ]
        if previous_version:
            assert version > previous_version
            args += [
                "--after",
                f"version:{previous_version}",
            ]
        args.append(f"version:{version}")
        return self.m.step("register release version with update server", args)

    def register_artifact(
        self,
        project,
        version,
        artifact_name,
        artifact_path,
        dryrun,  # pylint: disable=unused-argument
    ):
        """Registers a new versioned artifact with the update server.

        Args:
            project (string): A shared project namespace to scope this
                `artifact` under.
            version (ReleaseVersion): The version associated with this
                `artifact`.
            artifact_name (string): The artifact's name.
            artifact_path (string): The CIPD package path that the artifact was
                uploaded to.
            dryrun (bool): Whether to use the preprod update server backend.
        """

        args = [
            self._artifact_versioning_tool,
            "add-artifact",
            "--preprod",
            # TODO(https://fxbug.dev/422540705): Enable `--prod` once we've made
            # sure the recipes interact with the update server correctly.
            # "--preprod" if dryrun else "--prod",
            "--repo",
            project,
            "--version",
            f"version:{version}",
            artifact_name,
            artifact_path,
        ]
        return self.m.step("register versioned artifact with update server", args)

    @property
    def _artifact_versioning_tool(self):
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "turquoise_internal/infra/mos-artifact/${platform}",
        )
