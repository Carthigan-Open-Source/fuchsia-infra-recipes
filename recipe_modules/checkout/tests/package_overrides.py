# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
)
from RECIPE_MODULES.recipe_engine import file as file_module, json as json_module

_SAMPLE_DIGEST_A = "a" * 64 + "/123"
_SAMPLE_DIGEST_B = "b" * 64 + "/456"


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    checkout: checkout_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    json: json_module.TEST_API


def RunSteps(api: DEPS) -> None:
    api.checkout.fuchsia_with_options(
        manifest="minimal",
        remote="https://fuchsia.googlesource.com/integration",
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.buildbucket_util.test(
            "non_dict_package_overrides", tryjob=True, status="FAILURE"
        )
        + api.step_data(
            "checkout.read package overrides",
            api.file.read_json([]),
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            r"package_overrides\.json must contain a JSON object",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("clean_existing_directory", tryjob=True)
        + api.step_data(
            "checkout.read package overrides",
            api.file.read_json(
                {
                    "fuchsia/third_party/clang/${platform}": _SAMPLE_DIGEST_A,
                }
            ),
        )
        + api.step_data(
            "checkout.jiri package",
            api.json.output(
                [
                    {
                        "name": "fuchsia/third_party/clang/${platform}",
                        "path": "[START_DIR]/fuchsia/prebuilt/third_party/clang/linux-x64",
                        "version": "git_revision:pinned",
                        "manifest": "[START_DIR]/fuchsia/manifests/toolchain",
                    }
                ]
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "checkout.apply package overrides."
            "override prebuilt/third_party/clang/linux-x64.remove existing directory",
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.apply package overrides."
            "override prebuilt/third_party/clang/linux-x64.download",
            [
                "-digest",
                _SAMPLE_DIGEST_A,
                "-dir",
                "[START_DIR]/fuchsia/prebuilt/third_party/clang/linux-x64",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.jiri fetch-packages",
            ["-package-to-skip=fuchsia/third_party/clang/${platform}"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("shared_directory_preserves_siblings", tryjob=True)
        + api.step_data(
            "checkout.read package overrides",
            api.file.read_json(
                {
                    "fuchsia/prebuilt/bt-host/debug-symbols-x86_64": _SAMPLE_DIGEST_B,
                }
            ),
        )
        + api.step_data(
            "checkout.jiri package",
            api.json.output(
                [
                    {
                        "name": "fuchsia/prebuilt/bt-host/debug-symbols-x86_64",
                        "path": "[START_DIR]/fuchsia/prebuilt/.build-id",
                        "version": "git_revision:1",
                        "manifest": "[START_DIR]/fuchsia/manifests/prebuilts",
                    },
                    {
                        "name": "fuchsia/prebuilt/bt-host/debug-symbols-arm64",
                        "path": "[START_DIR]/fuchsia/prebuilt/.build-id",
                        "version": "git_revision:1",
                        "manifest": "[START_DIR]/fuchsia/manifests/prebuilts",
                    },
                ]
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "checkout.apply package overrides."
            "override prebuilt/_build-id fuchsia/prebuilt/bt-host/debug-symbols-x86_64."
            "remove jiri cache hash",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "checkout.apply package overrides."
            "override prebuilt/_build-id fuchsia/prebuilt/bt-host/debug-symbols-x86_64."
            "remove existing directory",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "destination_outside_checkout_root", tryjob=True, status="FAILURE"
        )
        + api.step_data(
            "checkout.read package overrides",
            api.file.read_json(
                {"fuchsia/third_party/clang/${platform}": _SAMPLE_DIGEST_A}
            ),
        )
        + api.step_data(
            "checkout.jiri package",
            api.json.output(
                [
                    {
                        "name": "fuchsia/third_party/clang/${platform}",
                        "path": "[START_DIR]/fuchsia/../outside",
                        "version": "git_revision:pinned",
                        "manifest": "[START_DIR]/fuchsia/manifests/toolchain",
                    }
                ]
            ),
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            r"resolves outside checkout root",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "destination_equals_checkout_root", tryjob=True, status="FAILURE"
        )
        + api.step_data(
            "checkout.read package overrides",
            api.file.read_json(
                {"fuchsia/third_party/clang/${platform}": _SAMPLE_DIGEST_A}
            ),
        )
        + api.step_data(
            "checkout.jiri package",
            api.json.output(
                [
                    {
                        "name": "fuchsia/third_party/clang/${platform}",
                        "path": "[START_DIR]/fuchsia",
                        "version": "git_revision:pinned",
                        "manifest": "[START_DIR]/fuchsia/manifests/toolchain",
                    }
                ]
            ),
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            r"resolves outside checkout root",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("missing_package", tryjob=True, status="FAILURE")
        + api.step_data(
            "checkout.read package overrides",
            api.file.read_json({"fuchsia/nonexistent/${platform}": _SAMPLE_DIGEST_A}),
        )
        + api.step_data(
            "checkout.jiri package",
            api.json.output([]),
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            r"not found in checkout",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("nested_child_package_preserves_dir", tryjob=True)
        + api.step_data(
            "checkout.read package overrides",
            api.file.read_json(
                {
                    "fuchsia/prebuilt/audio/tas5805m_config": _SAMPLE_DIGEST_A,
                }
            ),
        )
        + api.step_data(
            "checkout.jiri package",
            api.json.output(
                [
                    {
                        "name": "fuchsia/prebuilt/audio/tas5805m_config",
                        "path": "[START_DIR]/fuchsia/prebuilt/audio/config",
                        "version": "git_revision:1",
                        "manifest": "[START_DIR]/fuchsia/manifests/prebuilts",
                    },
                    {
                        "name": "fuchsia/prebuilt/audio/tas2770_config",
                        "path": "[START_DIR]/fuchsia/prebuilt/audio/config/tas2770",
                        "version": "git_revision:1",
                        "manifest": "[START_DIR]/fuchsia/manifests/prebuilts",
                    },
                ]
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "checkout.apply package overrides."
            "override prebuilt/audio/config fuchsia/prebuilt/audio/tas5805m_config."
            "remove jiri cache hash",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "checkout.apply package overrides."
            "override prebuilt/audio/config fuchsia/prebuilt/audio/tas5805m_config."
            "remove existing directory",
        )
        + api.post_process(post_process.DropExpectation)
    )

    def check_parent_before_child_order(check, steps):
        step_names = list(steps)
        parent_rm = (
            "checkout.apply package overrides."
            "override prebuilt/audio/config.remove existing directory"
        )
        parent_dl = (
            "checkout.apply package overrides.override prebuilt/audio/config.download"
        )
        child_dl = (
            "checkout.apply package overrides."
            "override prebuilt/audio/config/tas2770.download"
        )
        check(
            step_names.index(parent_rm)
            < step_names.index(parent_dl)
            < step_names.index(child_dl)
        )

    yield (
        api.buildbucket_util.test(
            "nested_parent_and_child_overrides_order", tryjob=True
        )
        + api.step_data(
            "checkout.read package overrides",
            api.file.read_json(
                {
                    "fuchsia/prebuilt/audio/tas2770_config": _SAMPLE_DIGEST_A,
                    "fuchsia/prebuilt/audio/tas5805m_config": _SAMPLE_DIGEST_B,
                }
            ),
        )
        + api.step_data(
            "checkout.jiri package",
            api.json.output(
                [
                    {
                        "name": "fuchsia/prebuilt/audio/tas2770_config",
                        "path": "[START_DIR]/fuchsia/prebuilt/audio/config/tas2770",
                        "version": "git_revision:1",
                        "manifest": "[START_DIR]/fuchsia/manifests/prebuilts",
                    },
                    {
                        "name": "fuchsia/prebuilt/audio/tas5805m_config",
                        "path": "[START_DIR]/fuchsia/prebuilt/audio/config",
                        "version": "git_revision:1",
                        "manifest": "[START_DIR]/fuchsia/manifests/prebuilts",
                    },
                ]
            ),
        )
        + api.post_check(check_parent_before_child_order)
        + api.post_process(
            post_process.DoesNotRun,
            "checkout.apply package overrides."
            "override prebuilt/audio/config/tas2770.remove existing directory",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("exclusive_shared_directory_cleans_once", tryjob=True)
        + api.step_data(
            "checkout.read package overrides",
            api.file.read_json(
                {
                    "fuchsia/prebuilt/virtualization/packages/termina_guest/kernel/x64": (
                        _SAMPLE_DIGEST_A
                    ),
                    "fuchsia/prebuilt/virtualization/packages/termina_guest/kernel/arm64": (
                        _SAMPLE_DIGEST_B
                    ),
                }
            ),
        )
        + api.step_data(
            "checkout.jiri package",
            api.json.output(
                [
                    {
                        "name": (
                            "fuchsia/prebuilt/virtualization/packages/"
                            "termina_guest/kernel/x64"
                        ),
                        "path": (
                            "[START_DIR]/fuchsia/prebuilt/virtualization/"
                            "packages/termina_guest/kernel"
                        ),
                        "version": "git_revision:1",
                        "manifest": "[START_DIR]/fuchsia/manifests/prebuilts",
                    },
                    {
                        "name": (
                            "fuchsia/prebuilt/virtualization/packages/"
                            "termina_guest/kernel/arm64"
                        ),
                        "path": (
                            "[START_DIR]/fuchsia/prebuilt/virtualization/"
                            "packages/termina_guest/kernel"
                        ),
                        "version": "git_revision:1",
                        "manifest": "[START_DIR]/fuchsia/manifests/prebuilts",
                    },
                ]
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "checkout.apply package overrides."
            "override prebuilt/virtualization/packages/termina_guest/kernel "
            "fuchsia/prebuilt/virtualization/packages/termina_guest/kernel/x64."
            "remove existing directory",
        )
        + api.post_process(
            post_process.MustRun,
            "checkout.apply package overrides."
            "override prebuilt/virtualization/packages/termina_guest/kernel "
            "fuchsia/prebuilt/virtualization/packages/termina_guest/kernel/x64."
            "download",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "checkout.apply package overrides."
            "override prebuilt/virtualization/packages/termina_guest/kernel "
            "fuchsia/prebuilt/virtualization/packages/termina_guest/kernel/arm64."
            "remove existing directory",
        )
        + api.post_process(
            post_process.MustRun,
            "checkout.apply package overrides."
            "override prebuilt/virtualization/packages/termina_guest/kernel "
            "fuchsia/prebuilt/virtualization/packages/termina_guest/kernel/arm64."
            "download",
        )
        + api.post_process(post_process.DropExpectation)
    )
