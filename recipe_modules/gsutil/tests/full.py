# Copyright 2013 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    gsutil as gsutil_module,
)
from RECIPE_MODULES.recipe_engine import (
    path as path_module,
    platform as platform_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket_util: buildbucket_util_module.API
    gsutil: gsutil_module.API
    path: path_module.API
    platform: platform_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    platform: platform_module.TEST_API


BUCKET = "example"


def RunSteps(api: DEPS):
    api.gsutil.upload_namespaced_file(
        BUCKET,
        api.path.cleanup_dir / "file",
        api.gsutil.join("path", "to", "file"),
        metadata={
            "Test-Field": "value",
            "Remove-Me": None,
            "x-custom-field": "custom-value",
            "Cache-Control": "no-cache",
        },
        unauthenticated_url=True,
        options={"parallel_composite_upload_threshold": "50M"},
    )

    api.gsutil.upload_namespaced_directory(
        api.path.cleanup_dir / "dir",
        BUCKET,
        "rsync_subpath",
        gzip_exts=["html"],
    )
    api.gsutil.upload_namespaced_directory(
        api.path.cleanup_dir / "dir",
        BUCKET,
        "cp_subpath",
        rsync=False,
        gzip_exts=["html"],
    )
    api.gsutil.upload(BUCKET, api.path.cleanup_dir / "dir", "dir", recursive=True)

    api.gsutil.copy(BUCKET, "foo", BUCKET, "bar", recursive=True)
    api.gsutil.download(BUCKET, "foo", "tmp/", recursive=True)

    api.gsutil.unauthenticated_url("https://storage.cloud.google.com/foo/bar")

    dir_url = api.gsutil.namespaced_directory_url("bucket", "foo")
    assert dir_url.endswith("builds/8945511751514863184/foo"), dir_url


def GenTests(api: TEST_DEPS):
    yield api.buildbucket_util.test("basic")
    yield (
        api.buildbucket_util.test("retry_on_failure")
        # Cover the windows-specific codepath.
        + api.platform.name("win")
        + api.step_data(f"upload cp_subpath to {BUCKET}", retcode=1)
    )
