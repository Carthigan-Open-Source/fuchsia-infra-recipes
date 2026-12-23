# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import baking_delay as baking_delay_module
from RECIPE_MODULES.recipe_engine import properties as properties_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    baking_delay: baking_delay_module.API
    properties: properties_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API


def RunSteps(api: DEPS) -> None:
    url: str = api.properties["url"]
    ref = api.properties.get("ref", None)
    expected = api.properties.get("expected")

    actual = api.baking_delay._normalize_repo_url(url, ref=ref)
    assert actual == expected, (
        f"For URL '{url}', ref '{ref}': expected '{expected}', got '{actual}'"
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    cases = [
        (
            "fuchsia_3p",
            "https://fuchsia.googlesource.com/third_party/github.com/google/flatbuffers",
            None,
            "fuchsia-third_party-github.com-google-flatbuffers",
        ),
        (
            "github_jq_git",
            "https://github.com/stedolan/jq.git",
            None,
            "github.com-stedolan-jq",
        ),
        (
            "turquoise_internal_integration",
            "https://turquoise-internal.googlesource.com/integration",
            None,
            "turquoise-internal-integration",
        ),
        (
            "github_jq_no_git",
            "github.com/stedolan/jq",
            None,
            "github.com-stedolan-jq",
        ),
        (
            "sso_fuchsia",
            "sso://fuchsia/integration",
            None,
            "fuchsia-integration",
        ),
        (
            "sso_turquoise",
            "sso://turquoise-internal/integration",
            None,
            "turquoise-internal-integration",
        ),
        (
            "ref_main_default",
            "https://github.com/stedolan/jq",
            "refs/heads/main",
            "github.com-stedolan-jq/main",
        ),
        (
            "ref_master_default",
            "https://github.com/stedolan/jq",
            "refs/heads/master",
            "github.com-stedolan-jq/master",
        ),
        (
            "ref_unprefixed_main",
            "https://github.com/stedolan/jq",
            "main",
            "github.com-stedolan-jq/main",
        ),
        (
            "tag_prefix_v_default",
            "https://github.com/stedolan/jq",
            "refs/tags/v",
            "github.com-stedolan-jq/v",
        ),
        (
            "ref_dev_branch",
            "https://github.com/stedolan/jq",
            "refs/heads/dev",
            "github.com-stedolan-jq/dev",
        ),
        (
            "ref_nested_branch",
            "https://github.com/stedolan/jq",
            "refs/heads/releases/canary",
            "github.com-stedolan-jq/releases-canary",
        ),
        (
            "ref_branch_starting_with_v",
            "https://github.com/stedolan/jq",
            "refs/heads/vulkan",
            "github.com-stedolan-jq/vulkan",
        ),
        (
            "ref_custom_tag",
            "https://github.com/stedolan/jq",
            "refs/tags/release-2026.01",
            "github.com-stedolan-jq/release-2026.01",
        ),
        (
            "tag_prefix_release",
            "https://github.com/stedolan/jq",
            "refs/tags/release-",
            "github.com-stedolan-jq/release",
        ),
        (
            "tag_prefix_canary",
            "https://github.com/stedolan/jq",
            "refs/tags/canary.",
            "github.com-stedolan-jq/canary",
        ),
        (
            "ref_empty_punctuation",
            "https://github.com/stedolan/jq",
            "refs/tags/---",
            "github.com-stedolan-jq",
        ),
    ]

    for name, url, ref, expected in cases:
        props = {"url": url, "expected": expected}
        if ref:
            props["ref"] = ref
        yield (
            api.test(name)
            + api.properties(**props)
            + api.post_process(post_process.DropExpectation)
        )

    yield (
        api.test("invalid_host_only")
        + api.properties(url="https://fuchsia.googlesource.com")
        + api.expect_exception("ValueError")
        + api.post_process(post_process.DropExpectation)
    )
