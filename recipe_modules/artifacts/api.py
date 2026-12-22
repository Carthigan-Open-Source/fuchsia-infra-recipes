# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api, step_data

if TYPE_CHECKING:
    from . import DEPS

# The path to the private key used to sign release builds. Only set on release
# builders.
RELEASE_PKEY_PATH = "/etc/release_keys/release_key.pem"

# The retcode that artifactory emits if a transient GCS error occurs.
# Keep in sync with https://fuchsia.googlesource.com/fuchsia/+/HEAD/tools/artifactory/cmd/up.go
TRANSIENT_ERROR_RETCODE = 3


class ArtifactsApi(recipe_api.RecipeApi):
    """API for interacting with build and test artifacts."""

    m: DEPS

    GCS_BUCKET_PROPERTY = "artifact_gcs_bucket"
    # Output property that is False if any provenance report in the build failed.
    UPLOAD_PROVENANCE_OK_PROPERTY = "upload_provenance_ok"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # A GCS bucket (str) to which a package repository may be uploaded.
        self.gcs_bucket: str | None = None
        # A unique identifier (str) giving a namespace in the GCS bucket under
        # which a package repository may be uploaded.
        self.namespace: str | None = None

    def initialize(self) -> None:
        # Whether every call to `report_provenance` so far has succeeded.
        self._upload_provenance_ok = True

    def build_path(self) -> str:
        assert self.namespace
        return f"builds/{self.namespace}"

    def _base_url(self, host: str | None = None) -> str:
        assert self.gcs_bucket
        if host:
            return f"http://{host}/{self.gcs_bucket}"
        return f"gs://{self.gcs_bucket}"

    def debug_symbol_url(self) -> str:
        """Returns the URL (str) of the artifact bucket's debug symbol path."""
        return f"{self._base_url()}/debug"

    def debuginfod_url(self) -> str:
        """Returns the URL (str) of the artifact bucket's debuginfod server path."""
        assert self.gcs_bucket
        return self.m.gsutil.http_url(self.gcs_bucket, "", unauthenticated_url=True)

    def build_url(self, host: str | None = None) -> str:
        """Returns the URL (str) of the uploaded build subdirectory.

        Args:
          host (str or None): The hosting address of the build artifacts; if
            unprovided, the default GCS URL will be constructed.
        """
        assert self.namespace
        return f"{self._base_url(host)}/{self.build_path()}"

    def package_repo_url(self, host: str | None = None) -> str:
        """Returns the URL (str) of an uploaded package repository.

        This assumes that we have already upload()ed to this bucket.

        Args:
          host (str or None): The hosting address of the package repository; if
           unprovided, the default GCS URL will be constructed.
        """
        return f"{self.build_url(host)}/packages/repository"

    def package_blob_url(self, host: str | None = None) -> str:
        """Returns the URL (str) of the blobs of an uploaded package repository.

        Args:
          host (str or None): The hosting address of the package repository; if
           unprovided, the default GCS URL will be constructed.
        """
        return f"{self._base_url(host)}/blobs"

    def image_url(self, host: str | None = None) -> str:
        """Returns the URL (str) of the uploaded images.

        Args:
          host (str or None): The hosting address of the images; if unprovided, the
           default GCS URL will be constructed.
        """
        return f"{self.build_url(host)}/images"

    def cloud_storage_url(self) -> str:
        return self.build_url(host="console.cloud.google.com/storage/browser")

    def assembly_manifest_url(self) -> str:
        """Returns the URL (str) of the assembly manifest from the GCS build artifacts."""
        return f"{self._base_url()}/{self.build_path()}/assembly_manifests/fuchsia.json"

    def verify_blobs(
        self, step_name: str, upload_manifest_json_input: config_types.Path
    ) -> step_data.StepData:
        """Verify blobs per the input upload manifest.

        Args:
            step_name (str): Name of the step.
            upload_manifest_json_input (Path): Path of upload manifest as JSON.

        Raises:
            StepFailure: One or more blobs is not valid.
        """
        cmd = [
            self._gcs_util_tool,
            "verify-blobs",
            "-blobfs-compression-path",
            self._blobfs_compression_tool,
            "-manifest-path",
            upload_manifest_json_input,
        ]
        return self.m.step(step_name, cmd)

    def upload(
        self,
        step_name: str,
        upload_manifest_json_input: config_types.Path,
        sign_artifacts: bool = False,
        timeout_secs: int = 45 * 60,
    ) -> None:
        """Upload build artifacts to GCS per the input upload manifest.

        Args:
            step_name (str): Name of the step.
            upload_manifest_json_input (Path): Path of upload manifest as JSON.
            sign_artifacts (bool): Whether to sign the artifacts and attach the
              signatures to the uploaded files.
            timeout_secs (int): A timeout for the step in seconds.
        """
        assert self.gcs_bucket and self.namespace
        cmd = [
            self._gcs_util_tool,
            "up",
            "-bucket",
            self.gcs_bucket,
            "-namespace",
            self.build_path(),
            "-manifest-path",
            upload_manifest_json_input,
        ]
        if sign_artifacts:
            cmd.extend(["-pkey", RELEASE_PKEY_PATH])

        step = None
        try:
            step = self.m.step(step_name, cmd, timeout=timeout_secs)
        except self.m.step.StepFailure as e:
            step = self.m.step.active_result
            if e.was_cancelled:
                raise
            if e.had_timeout:
                step.presentation.status = self.m.step.EXCEPTION
                raise self.m.step.InfraFailure(
                    f"Artifact upload timed out after {int(timeout_secs / 60)} minutes."
                )
            if e.retcode == TRANSIENT_ERROR_RETCODE:
                step.presentation.status = self.m.step.EXCEPTION
                raise self.m.step.InfraFailure(
                    f"Transient GCS error during artifact upload. See '{step_name}' stdout for details."
                )
            raise
        finally:
            if step:
                step.presentation.links["build_artifacts"] = self.cloud_storage_url()
                # The following tools depend on this property:
                # * fuchsia.googlesource.com/infra/infra/+/main/cmd/artifacts
                # * bisect-tool
                step.presentation.properties[self.GCS_BUCKET_PROPERTY] = self.gcs_bucket

    def report_provenance(
        self, step_name: str, upload_manifest_json_input: config_types.Path
    ) -> None:
        """Report the objects written by `upload` to the local BCID provenance
        server, so that provenance can be generated for them.

        Every object uploaded under this build's namespace is reported with
        its SHA-256 and GCS URI. Objects that are deduplicated across builds
        (blobs, debug symbols) are not reported. This is best-effort: if the
        report fails the step is marked as a warning and the build goes on,
        and the `upload_provenance_ok` output property is set to False so
        that such builds are easy to find.

        Args:
            step_name (str): Name of the step.
            upload_manifest_json_input (Path): Path of upload manifest as JSON,
              the same one that was passed to `upload`.
        """
        assert self.gcs_bucket and self.namespace
        cmd = [
            "python3",
            "-u",
            self.resource("report_provenance.py"),
            "--broker",
            self.m.bcid_reporter.bcid_reporter_path,
            "--bucket",
            self.gcs_bucket,
            "--namespace",
            self.build_path(),
            "--manifest-path",
            upload_manifest_json_input,
        ]
        try:
            step = self.m.step(step_name, cmd)
        except self.m.step.StepFailure as e:
            if e.was_cancelled:
                raise
            self._upload_provenance_ok = False
            step = self.m.step.active_result
            step.presentation.status = self.m.step.WARNING
            step.presentation.step_text = (
                "failed to report the uploaded artifacts to the provenance server"
            )
        step.presentation.properties[self.UPLOAD_PROVENANCE_OK_PROPERTY] = (
            self._upload_provenance_ok
        )

    def download(
        self,
        step_name: str,
        src: str,
        dest: config_types.Path,
        from_root: bool = False,
    ) -> None:
        """Downloads the specified artifact.

        Args:
          step_name (str): The name of the step.
          src (str): The path of the artifact to download.
          dest (Path): The path to download the artifact to.
          from_root (bool): If true, the `src` will be taken to be relative to
            the GCS bucket (for shared artifacts like blobs and debug binaries),
            else it will be relative to the builds/UUID subdirectory.
        """
        self.m.gsutil.download(
            # TODO: Assert self.gcs_bucket once recipes/fuchsia/coverage.py
            # test mocks set artifact_gcs_bucket on subbuilds.
            str(self.gcs_bucket),
            src if from_root else f"{self.build_path()}/{src}",
            dest,
            name=step_name,
        )

    @property
    def _blobfs_compression_tool(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("blobfs_compression/cipd.ensure"),
            "fuchsia/tools/blobfs-compression/${platform}",
        )

    @property
    def _gcs_util_tool(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("gcs_util/cipd.ensure"),
            "fuchsia/infra/gcs-util/${platform}",
        )
