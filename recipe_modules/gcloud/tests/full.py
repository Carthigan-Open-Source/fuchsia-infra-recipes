# Copyright 2019 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import gcloud as gcloud_module
from RECIPE_MODULES.recipe_engine import path as path_module, step as step_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gcloud: gcloud_module.API
    path: path_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    gcloud: gcloud_module.TEST_API


def RunSteps(api: DEPS) -> None:
    api.gcloud(
        "alpha",
        "remote-build-execution",
        "worker-pools",
        "list",
        "--project=goma-fuchsia",
        "--instance=default_instance",
    )
    api.gcloud("help")
    api.gcloud.container_image_exists("gcr.io/goma_fuchsia/fuchsia_linux/base")
    api.gcloud.patch_gcloud_invoker()
    api.gcloud.patch_gcloud_invoker()

    joined_path = api.gcloud.storage_join("dir", "subdir")
    api.step.empty("joined path", step_text=joined_path)

    objects = api.gcloud.storage_list("example-bucket", "dir")
    api.step.empty("found objects", step_text=str(len(objects)))

    failed_objects = api.gcloud.storage_list(
        "example-bucket",
        "nonexistent",
        step_name="custom list nonexistent",
        ok_ret="any",
    )
    api.step.empty("failed count", step_text=str(len(failed_objects)))

    default_objects = api.gcloud.storage_list(
        "example-bucket",
        "default",
        step_name="gcloud storage ls",
    )
    api.step.empty("default count", step_text=str(len(default_objects)))

    inline_objects = api.gcloud.storage_list(
        "example-bucket",
        "inline",
        test_data=[{"name": "gs://example-bucket/inline/file"}],
    )
    api.step.empty("inline count", step_text=str(len(inline_objects)))

    api.gcloud.storage_upload(
        "example-bucket",
        "/path/to/single_file",
        "dir/file1",
    )

    single_path = api.path.start_dir / "file_a"
    api.gcloud.storage_upload(
        "example-bucket",
        single_path,
        "dir/file2",
        step_name="custom upload single",
    )

    multi_paths = [api.path.start_dir / "file1", api.path.start_dir / "file2"]
    api.gcloud.storage_upload(
        "example-bucket",
        multi_paths,
        "dir",
    )

    api.gcloud.storage_upload(
        "example-bucket",
        "/path/to/overwrite_file",
        "dir/overwrite",
        no_clobber=True,
        step_name="custom upload no overwrite",
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("example")
        + api.gcloud.storage_list(
            [
                {
                    "name": "gs://example-bucket/dir/file1",
                    "create_time": "2026-08-01T00:00:00Z",
                    "size": 0,
                }
            ],
            bucket="example-bucket",
            path="dir",
        )
        + api.gcloud.storage_list(
            [],
            step_name="custom list nonexistent",
            retcode=1,
        )
        + api.gcloud.storage_list(
            [],
            step_name="gcloud storage ls",
        )
        + api.post_process(
            post_process.StepCommandContains,
            "gcloud storage ls gs://example-bucket/dir",
            ["storage", "ls", "--json", "gs://example-bucket/dir"],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "joined path",
            "dir/subdir",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "found objects",
            "1",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "failed count",
            "0",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "default count",
            "0",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "inline count",
            "1",
        )
        + api.post_process(
            post_process.HasLog,
            "gcloud storage ls gs://example-bucket/dir",
            "json.output",
        )
        + api.post_process(
            post_process.DoesNotHaveLog,
            "gcloud storage ls gs://example-bucket/dir",
            "json.output (invalid)",
        )
        + api.post_process(
            post_process.DoesNotHaveLog,
            "gcloud storage ls gs://example-bucket/dir",
            "json.output (exception)",
        )
        + api.post_process(
            post_process.DoesNotHaveLog,
            "gcloud storage ls gs://example-bucket/inline",
            "json.output (invalid)",
        )
        + api.post_process(
            post_process.StepCommandContains,
            "gcloud storage upload (2 items)",
            [
                "storage",
                "cp",
                "[START_DIR]/file1",
                "[START_DIR]/file2",
                "gs://example-bucket/dir",
            ],
        )
        + api.post_process(
            post_process.StepCommandDoesNotContain,
            "gcloud storage upload (2 items)",
            ["--no-clobber"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "custom upload no overwrite",
            [
                "storage",
                "cp",
                "--no-clobber",
                "/path/to/overwrite_file",
                "gs://example-bucket/dir/overwrite",
            ],
        )
    )

    yield (
        api.test("default_test_api_step_name")
        + api.gcloud.storage_list([])
        + api.post_process(post_process.StepSuccess, "gcloud storage ls")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("storage_upload_failure", status="INFRA_FAILURE")
        + api.step_data("gcloud storage upload (1 items)", retcode=1)
        + api.post_process(
            post_process.StepException, "gcloud storage upload (1 items)"
        )
        + api.post_process(post_process.DropExpectation)
    )
