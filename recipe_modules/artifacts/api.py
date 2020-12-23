# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can
# found in the LICENSE file.

from recipe_engine import recipe_api

# The path to the private key used to sign release builds. Only set on release
# builders.
RELEASE_PKEY_PATH = "/etc/release_keys/release_key.pem"

# The version of the GCE Mediator client to use.
GCEM_CLIENT_CIPD_REVISION = "g3-revision:gce-mediator-client_20201221_RC00"


class ArtifactsApi(recipe_api.RecipeApi):
    """API for interacting with build and test artifacts."""

    def __init__(self, *args, **kwargs):
        super(ArtifactsApi, self).__init__(*args, **kwargs)
        # A GCS bucket (str) to which a package repository may be uploaded.
        self.gcs_bucket = None
        # A unique identifier (str) giving a namespace in the GCS bucket under
        # which a package repository may be uploaded.
        self.uuid = None

    def _base_url(self, host=None):
        assert self.gcs_bucket
        if host:
            return "http://%s/%s" % (host, self.gcs_bucket)
        return "gs://%s" % self.gcs_bucket

    def debug_symbol_url(self):
        """Returns the URL (str) of the artifact bucket's debug symbol path."""
        return "%s/debug" % self._base_url()

    def build_url(self, host=None):
        """Returns the URL (str) of the uploaded build subdirectory.

        Args:
          host (str or None): The hosting address of the build artifacts; if
            unprovided, the default GCS URL will be constructed.
        """
        assert self.uuid
        return "%s/builds/%s" % (self._base_url(host), self.uuid)

    def package_repo_url(self, host=None):
        """Returns the URL (str) of an uploaded package repository.

        This assumes that we have already upload()ed to this bucket.

        Args:
          host (str or None): The hosting address of the package repository; if
           unprovided, the default GCS URL will be constructed.
        """
        return "%s/packages/repository" % self.build_url(host)

    def package_blob_url(self, host=None):
        """Returns the URL (str) of the blobs of an uploaded package repository.

        Args:
          host (str or None): The hosting address of the package repository; if
           unprovided, the default GCS URL will be constructed.
        """
        return "%s/blobs" % self._base_url(host)

    def image_url(self, host=None):
        """Returns the URL (str) of the uploaded images.

        Args:
          host (str or None): The hosting address of the images; if unprovided, the
           default GCS URL will be constructed.
        """
        return "%s/images" % self.build_url(host)

    def cloud_storage_url(self):
        return self.build_url(host="console.cloud.google.com/storage/browser")

    def create_gce_image(
        self, dev, build_results, swarming_server, swarming_task_id, timeout_secs=5 * 60
    ):
        """Uses a build's UEFI disk artifact to create a fuchsia image on google compute.

        Args:
          dev (bool): true if recipe running in dev, false if running in prod.
          build_results (api.build.FuchsiaBuildResults): the results of a build.
          swarming_server(string): the swarming server this task is running on.
          swarming_task_id(string): the swarming task ID of this build.
          timeout_secs(int): the number of seconds to wait for GCE image creation.
        """
        assert self.gcs_bucket and self.uuid
        gcem_cli_path = self.m.cipd.ensure_tool(
            "fuchsia/gce_mediator/client/gcem_client", GCEM_CLIENT_CIPD_REVISION
        )

        if dev:
            gcem_host = "fuchsia-gce-mediator-dev.uc.r.appspot.com"
            cloud_project = "fuchsia-testing-vms-dev"
        else:
            gcem_host = "fuchsia-gce-mediator-prod.uc.r.appspot.com"
            cloud_project = "fuchsia-testing-vms"

        # The GCS path is initialized as an empty string. If it is not found, the
        # gcem_client tool below will catch the error, so we don't need another
        # check here.
        gcs_path = ""
        for image in build_results.gn_results.image_manifest:
            if image["name"] == "uefi-disk":
                # The filename here must match the canonical GCE image name used
                # in artifactory here:
                # http://cs/fuchsia/fuchsia-mirror/tools/artifactory/images.go?l=22&rcl=024bd7b06c1667a0eb38484320d73997344c3185
                gcs_path = (
                    "https://storage.googleapis.com/%s/builds/%s/images/%s/disk.tar.gz"
                    % (self.gcs_bucket, self.uuid, self.m.path.dirname(image["path"]),)
                )
                break

        cmd = [
            gcem_cli_path,
            "create-image",
            "-host",
            gcem_host,
            "-project",
            cloud_project,
            "-swarming-host",
            swarming_server,
            "-build-id",
            swarming_task_id,
            "-gcs-path",
            gcs_path,
        ]

        self.m.step("create GCE Image", cmd, timeout=timeout_secs)

    def upload(
        self,
        step_name,
        build,
        upload_host_tests,
        sign_artifacts=False,
        timeout_secs=30 * 60,
    ):
        """Uploads built and assembled artifacts.

        This includes package metadata, blobs, keys, and debug binaries.

        Args:
          step_name (str): The name of the step.
          build (api.build.FuchsiaBuildResults): the results of a build.
          upload_host_tests (bool): Whether or not to upload host tests.
          sign_artifacts (bool): Whether to sign the artifacts and attach the
            signatures to the uploaded files.
          timeout_secs (int): A timeout for the step in seconds.
        """
        assert self.gcs_bucket and self.uuid
        cmd = [
            build.tool("artifactory"),
            "up",
            "-bucket",
            self.gcs_bucket,
            "-uuid",
            self.uuid,
        ]
        if upload_host_tests:
            cmd.append("-upload-host-tests")
        if sign_artifacts:
            cmd.extend(["-pkey", RELEASE_PKEY_PATH])

        cmd.append(build.fuchsia_build_dir)
        step = self.m.step(step_name, cmd, timeout=timeout_secs)
        step.presentation.links["build_artifacts"] = self.cloud_storage_url()
