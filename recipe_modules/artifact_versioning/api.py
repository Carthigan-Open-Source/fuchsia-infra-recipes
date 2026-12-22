# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import dataclasses
import functools
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api, step_data

if TYPE_CHECKING:
    from . import DEPS

SCOPES = [
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/userinfo.email",
]


@dataclasses.dataclass(frozen=True)
class ArtifactMetadata:
    """Represents the metadata associated with a single artifact."""

    repository: str
    version: str
    name: str


class ArtifactVersioningAPI(recipe_api.RecipeApi):
    """APIs for registering versioned assembly artifacts with an update server."""

    m: DEPS

    ArtifactMetadata = ArtifactMetadata

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        self._preflighted_artifact_name_to_path: dict[str, config_types.Path | str] = {}

    def register_version(
        self,
        repository: str,
        previous_version: str | None,
        version: str,
        dryrun: bool,
        suppress_errors: bool = False,
    ) -> step_data.StepData:
        """Registers a new release version with the update server.

        Args:
            repository (string): A shared repository namespace to scope this
                `version` under.
            previous_version (string | None): The version preceding this
                `version`.
            version (string): The new version to register.
            dryrun (bool): Whether to use the preprod update server backend.
            suppress_errors (bool): Whether to ignore errors from the artifact versioning tool.
                Defaults to False.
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
        return self.m.step(
            "register release version with update server",
            args,
            ok_ret="any" if suppress_errors else (0,),
        )

    def get_artifact_metadata(
        self,
        artifact_src: config_types.Path | str,
        mock_for_tests: ArtifactMetadata | None = None,
    ) -> ArtifactMetadata | None:
        """Gets the metadata associated with the assembly artifact.

        Returns `None` if `artifact_src` is not an assembly artifact.

        Note: Artifact metadata lookup is cached, making it efficient to requery.

        Args:
            artifact_src (Path): A local path to the artifact directory.
            mock_for_tests (ArtifactMetadata): Optionally specify a mock value to return in the
                context of recipe testing.

        Returns:
            ArtifactMetadata | None: The assembly artifact's metadata, if it exists.
        """
        with self.m.step.nest(
            f"get artifact metadata: {self.m.path.basename(artifact_src)}"
        ):
            ffx_metadata = self._ffx_product_get_version(artifact_src)

        # `ffx product get-version` exit code is nonzero so it's not a valid artifact.
        if ffx_metadata is None:
            self.m.step.empty(f"not an assembly artifact: {artifact_src}")
            return None

        # `ffx product get-version` had empty output, which might mean no step data.
        # We return `mock_for_tests` here instead of in `_ffx_product_get_version`, since we don't
        # want `functools.cache` to capture the `mock_for_tests` argument.
        if ffx_metadata == {} and self._test_data.enabled:
            return mock_for_tests

        try:
            return ArtifactMetadata(
                repository=ffx_metadata["repository_sanitized"],
                version=ffx_metadata["version_sanitized"],
                name=ffx_metadata["name_sanitized"],
            )
        except KeyError:
            raise self.m.step.InfraFailure(
                f'Incomplete artifact metadata at "{artifact_src}": {ffx_metadata}'
            )

    @functools.cache
    def _ffx_product_get_version(
        self, artifact_src: config_types.Path | str
    ) -> dict[str, str] | None:
        cmd = [
            self._ffx_tool,
            "--machine",
            "json",
            "product",
            "get-version",
            artifact_src,
        ]
        step = self.m.step(
            f"ffx product get-version {self.m.path.basename(artifact_src)}",
            cmd,
            stdout=self.m.raw_io.output_text(),
            ok_ret=(0, 1),
        )
        if step.exc_result.retcode:
            return None
        return self.m.json.loads(step.stdout.strip() or "{}")

    def register_artifact_preflight(
        self,
        repository: str,
        artifact_src: config_types.Path | str,
        mock_for_tests: ArtifactMetadata | None = None,
    ) -> ArtifactMetadata:
        """Validates a new versioned artifact which can later be registered the update server.

        While this method will be automatically invoked by `register_artifact`, it can be helpful to
        explicitly preflight artifacts when not registering artifacts to catch collision errors
        caused by misconfiguration early in CQ.

        This method is stateful -- once an artifact with a given name is preflighted, attempting to
        preflight another artifact with the same name will raise an InfraFailure describing the
        collision.

        Args:
            repository (string): A shared repository namespace to scope the
                artifact under.
                Must be consistent with the metadata within the artifact_src.
            artifact_src (Path): A local path to the artifact directory.
            mock_for_tests (ArtifactMetadata): Optionally specify a mock value to return in the
                context of recipe testing.
        Returns:
            ArtifactMetadata: The artifact metadata.
        """
        artifact = self.get_artifact_metadata(
            artifact_src,
            mock_for_tests
            or ArtifactMetadata(
                repository=repository,
                version="unknown-version",
                name=self.m.path.basename(artifact_src),
            ),
        )

        with self.m.step.nest(
            f"validate artifact: {self.m.path.basename(artifact_src)}"
        ):
            if not artifact:
                raise self.m.step.InfraFailure(
                    f"Invalid assembly artifact path: {artifact_src}"
                )

            if artifact.repository != repository:
                raise self.m.step.InfraFailure(
                    "The repository id specified for the assembly artifact must match the "
                    + f'artifact\'s metadata!\nExpected repository: "{repository}"\n'
                    + f"Actual metadata: {repr(artifact)}"
                )

            previous_artifact_src = self._preflighted_artifact_name_to_path.get(
                artifact.name
            )
            if previous_artifact_src:
                raise self.m.step.InfraFailure(
                    f"The artifact {artifact.name} has already been preflighted.\nThis probably "
                    + "means there are 2 artifacts with the same name, which might lead to an "
                    + f'upstream collision.\nFirst artifact path: "{previous_artifact_src}"\n'
                    + f'Second artifact path: "{artifact_src}"'
                )
            self._preflighted_artifact_name_to_path[artifact.name] = artifact_src

            return artifact

    def register_artifact(
        self,
        repository: str,
        version: str,
        artifact_src: config_types.Path | str,
        artifact_dest: str,
        artifact_tag: str,
        dryrun: bool,
        aliases: list[str] | None = None,
    ) -> step_data.StepData:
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
            aliases (list[str] | None): Aliases to apply to the uploaded artifact.
        """
        artifact = self.register_artifact_preflight(
            repository,
            artifact_src,
            ArtifactMetadata(
                repository=repository,
                version=version,
                name=self.m.path.basename(artifact_src),
            ),
        )

        # Don't add this check to `register_artifact_preflight`, since CQ runs don't have the same
        # version specifier consistency guarantees between infra, ffx, and the assembly artifact.
        # This means we'll need to wait for the canary postsubmit builders to validate the version
        # format returned from `ffx product get-version`, but we can't do any better since CQ
        # doesn't use canary version ids.
        if artifact.version != version:
            raise self.m.step.InfraFailure(
                "The version id specified for the assembly artifact must match the artifact's "
                + f'metadata!\nExpected version: "{version}"\n'
                + f"Actual metadata: {repr(artifact)}"
            )

        args = [
            self._artifact_versioning_tool,
            "add-artifact",
            "--preprod" if dryrun else "--prod",
            "--repo",
            repository,
            "--version",
            version,
        ]
        if aliases:
            for alias in aliases:
                args.extend(["--alias", alias])
        args.extend(
            [
                artifact.name,
                f"{artifact_dest}@{artifact_tag}",
            ]
        )
        return self.m.step(f"register artifact: {artifact.name}@{version}", args)

    @property
    def _artifact_versioning_tool(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("mos-artifact/cipd.ensure"),
            "turquoise_internal/infra/mos-artifact/${platform}",
        )

    @property
    def _ffx_tool(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("ffx/cipd.ensure"),
            "fuchsia/tools/ffx/${platform}",
        )
