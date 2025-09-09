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

    def register_version(self, repository, previous_version, version, dryrun):
        """Registers a new release version with the update server.

        Args:
            repository (string): A shared repository namespace to scope this
                `version` under.
            previous_version (Optional[string]): The version preceding this
                `version`.
            version (string): The new version to register.
            dryrun (bool): Whether to use the preprod update server backend.
        """

        args = [
            self._artifact_versioning_tool,
            "add-version",
            "--preprod" if dryrun else "--prod",
            "--repo",
            repository,
        ]
        if previous_version:
            args += [
                "--after",
                previous_version,
            ]
        args.append(version)
        return self.m.step("register release version with update server", args)

    def _get_artifact_metadata(self, artifact_src, mock_for_tests) -> dict[str, str]:
        cmd = [
            self._ffx_tool,
            "--machine",
            "json",
            "product",
            "get-version",
            artifact_src,
        ]
        raw_metadata = (
            self.m.step(
                "get artifact metadata",
                cmd,
                stdout=self.m.raw_io.output_text(),
            ).stdout.strip()
            or "{}"
        )
        result = self.m.json.loads(raw_metadata)
        if not result and self._test_data.enabled:
            result = mock_for_tests
        return result

    def get_artifact_version(
        self, artifact_src, mock_for_tests="default-mock-artifact-version"
    ) -> str:
        """Gets the version string associated with the assembly artifact.

        Args:
            artifact_src (Path): A local path to the artifact directory.
            mock_for_tests (string): Optionally specify a mock value to return in the context of
                recipe testing.

        Returns:
            str: The version associated with the artifact.
        """
        return self._get_artifact_metadata(
            artifact_src, {"version_sanitized": mock_for_tests}
        )["version_sanitized"]

    def register_artifact(
        self,
        repository,
        version,
        artifact_src,
        artifact_dest,
        artifact_tag,
        dryrun,
    ):
        """Registers a new versioned artifact with the update server.

        Args:
            repository (string): A shared repository namespace to scope the
                artifact under.
                Must be consistent with the metadata within the artifact_src.
            version (string): The version associated with the artifact.
                Must be consistent with the metadata within the artifact_src.
            artifact_src (Path): A local path to the artifact directory.
            artifact_dest (string): The CIPD package path that the artifact was
                uploaded to.
            artifact_tag (string): The CIPD tag associated with the uploaded
                artifact instance.
            dryrun (bool): Whether to use the preprod update server backend.
        """

        artifact_metadata = self._get_artifact_metadata(
            artifact_src,
            {
                "repository_sanitized": repository,
                "version_sanitized": version,
                "name_sanitized": self.m.path.basename(artifact_src),
            },
        )

        if artifact_metadata["repository_sanitized"] != repository:
            raise self.m.step.InfraFailure(
                "The repository id specified for the assembly artifact must match the artifact's "
                + f'metadata!\nExpected repository: "{repository}"\n'
                + f"Actual metadata: {repr(artifact_metadata)}"
            )
        if artifact_metadata["version_sanitized"] != version:
            raise self.m.step.InfraFailure(
                "The version id specified for the assembly artifact must match the artifact's "
                + f'metadata!\nExpected version: "{version}"\n'
                + f"Actual metadata: {repr(artifact_metadata)}"
            )

        args = [
            self._artifact_versioning_tool,
            "add-artifact",
            "--preprod" if dryrun else "--prod",
            "--repo",
            repository,
            "--version",
            version,
            artifact_metadata["name_sanitized"],
            f"{artifact_dest}@{artifact_tag}",
        ]
        return self.m.step("register versioned artifact with update server", args)

    @property
    def _artifact_versioning_tool(self):
        return self.m.cipd_ensure(
            self.resource("mos-artifact/cipd.ensure"),
            "turquoise_internal/infra/mos-artifact/${platform}",
        )

    @property
    def _ffx_tool(self):
        return self.m.cipd_ensure(
            self.resource("ffx/cipd.ensure"),
            "fuchsia/tools/ffx/${platform}",
        )
