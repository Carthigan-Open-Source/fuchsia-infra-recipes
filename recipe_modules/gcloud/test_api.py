# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from recipe_engine import recipe_test_api, step_data


class GCloudTestApi(recipe_test_api.RecipeTestApi):
    """Test API for the gcloud recipe module."""

    def storage_list(
        self,
        objects: Sequence[dict[str, Any]],
        bucket: str | None = None,
        path: str = "",
        step_name: str | None = None,
        retcode: int = 0,
    ) -> step_data.StepData:
        """Mocks gcloud storage ls JSON output."""
        if not step_name:
            if bucket:
                subpath = path.strip("/")
                url = f"gs://{bucket}/{subpath}"
                step_name = f"gcloud storage ls {url}"
            else:
                step_name = "gcloud storage ls"
        return self.step_data(
            step_name,
            self.m.json.output_stream(list(objects)),
            retcode=retcode,
        )
