# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, cast

from recipe_engine import config_types, recipe_api, recipe_test_api, step_data

if TYPE_CHECKING:
    from . import DEPS, TEST_API


class GCloudApi(recipe_api.RecipeApi):
    """GCloudApi provides support for common gcloud operations."""

    m: DEPS
    test_api: TEST_API

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.gcloud_patched = False

    @property
    def _gcloud_executable(self) -> config_types.Path:
        gcloud_path = self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "infra/3pp/tools/gcloud/${platform}",
            executable_path="bin/gcloud",
        )
        return gcloud_path

    def __call__(
        self, *args: str | config_types.Path, **kwargs: Any
    ) -> step_data.StepData:
        """Executes specified gcloud command."""
        step_name = kwargs.pop("step_name", f"gcloud {args[0]}")
        cmd = [self._gcloud_executable] + list(args)
        return self.m.step(step_name, cmd, **kwargs)

    def container_image_exists(self, image: str) -> bool:
        step_result = self(
            "container",
            "images",
            "describe",
            image,
            ok_ret="any",
            step_name=f"check existence of {image}",
        )
        return step_result.retcode == 0

    def patch_gcloud_invoker(self) -> None:
        """GCloud invoker has issues when running on bots, this API
        patches the invoker to make it compatible with bots' python binary.
        """
        if self.gcloud_patched or not self._gcloud_executable:
            return
        gcloud_path = self._gcloud_executable.parent.parent / "bin/gcloud"
        self.m.file.remove("remove gcloud wrapper", gcloud_path)
        self.m.file.copy(
            "copy patched gcloud",
            self.resource("gcloud"),
            gcloud_path,
        )
        self.gcloud_patched = True

    def storage_join(self, *parts: str) -> str:
        """Constructs a GCS subpath from composite path parts."""
        return "/".join(p.strip("/") for p in parts if p.strip("/"))

    def storage_list(
        self,
        bucket: str,
        path: str,
        step_name: str | None = None,
        test_data: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        """Lists GCS objects under the given bucket and path prefix.

        Args:
            bucket: GCS bucket name
            path: Subpath prefix within the bucket (e.g. 'contrib/jq').
            step_name: Optional step name.
            test_data: Optional mock data to return during testing.

        Returns:
            A list of object metadata dictionaries (e.g. name, size, create_time).
            Will result in an infra failure if return is non-zero, which can be
            suppressed by passing ok_ret.
        """
        subpath = path.strip("/")
        gcs_url = f"gs://{bucket}/{subpath}"

        if test_data is not None:
            kwargs["step_test_data"] = lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.json.test_api
            ).output_stream(test_data)
        elif "step_test_data" not in kwargs:
            kwargs["step_test_data"] = lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.json.test_api
            ).output_stream([])

        kwargs.setdefault("infra_step", True)
        step_result = self(
            "storage",
            "ls",
            "--json",
            gcs_url,
            stdout=self.m.json.output(),
            step_name=step_name or f"gcloud storage ls {gcs_url}",
            **kwargs,
        )
        if step_result.retcode != 0:
            return []
        return step_result.stdout or []

    def _storage_cp(
        self,
        src_paths: Sequence[config_types.Path | str] | config_types.Path | str,
        dst_url: str,
        step_name: str,
        no_clobber: bool = False,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Internal helper to execute `gcloud storage cp`."""
        if isinstance(src_paths, (str, config_types.Path)):
            src_paths = [src_paths]

        kwargs.setdefault("infra_step", True)
        flags = []
        if no_clobber:
            flags.append("--no-clobber")
        args = ["storage", "cp"] + flags + [str(p) for p in src_paths] + [dst_url]
        return self(*args, step_name=step_name, **kwargs)

    def storage_upload(
        self,
        bucket: str,
        src_paths: Sequence[config_types.Path | str] | config_types.Path | str,
        dst_path: str,
        no_clobber: bool = False,
        step_name: str | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Uploads local file(s) to GCS.

        Args:
            bucket: GCS bucket name without gs://.
            src_paths: A single local source path or a sequence of local source paths.
            dst_path: Destination subpath within the bucket.
            no_clobber: If True, prevents overwriting existing objects. Defaults to False.
            step_name: Optional step name.
        """
        num_items = (
            1 if isinstance(src_paths, (str, config_types.Path)) else len(src_paths)
        )
        dst_url = f"gs://{bucket}/{dst_path}"

        return self._storage_cp(
            src_paths=src_paths,
            dst_url=dst_url,
            no_clobber=no_clobber,
            step_name=step_name or f"gcloud storage upload ({num_items} items)",
            **kwargs,
        )
