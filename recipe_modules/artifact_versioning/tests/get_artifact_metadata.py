# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import artifact_versioning as artifact_versioning_module
from RECIPE_MODULES.recipe_engine import (
    path as path_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    artifact_versioning: artifact_versioning_module.API
    path: path_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    raw_io: raw_io_module.TEST_API


def RunSteps(api: DEPS) -> None:
    metadata = api.artifact_versioning.get_artifact_metadata(
        api.path.cleanup_dir / "path" / "to" / "artifact-src",
        api.artifact_versioning.ArtifactMetadata(
            repository="mock-for-tests-repository",
            version="mock-for-tests-version",
            name="mock-for-tests-name",
        ),
    )
    api.step.empty(f"got_metadata: {repr(metadata)}")


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")

    yield (
        api.test("custom-metadata")
        + api.step_data(
            "get artifact metadata: artifact-src.ffx product get-version artifact-src",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "custom-metadata-repository",
                    "version_sanitized": "custom-metadata-version",
                    "name_sanitized": "custom-metadata-name"
                }
                """
            ),
        )
    )

    yield (
        api.test("ffx-get-version-error")
        + api.step_data(
            "get artifact metadata: artifact-src.ffx product get-version artifact-src",
            stderr=api.raw_io.output_text("Invalid assembly artifact."),
            retcode=1,
        )
    )

    yield (
        api.test("missing-metadata-key", status="INFRA_FAILURE")
        + api.step_data(
            "get artifact metadata: artifact-src.ffx product get-version artifact-src",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "the-correct-repository",
                    "name_sanitized": "the-correct-name"
                }
                """
            ),
        )
    )
