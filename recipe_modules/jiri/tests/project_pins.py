# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import jiri as jiri_module
from RECIPE_MODULES.recipe_engine import path as path_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    jiri: jiri_module.API
    path: path_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    jiri: jiri_module.TEST_API


def RunSteps(api: DEPS) -> None:
    checkout_root = api.path.start_dir / "fuchsia"
    projects = api.jiri.project_pins(checkout_root)

    if "petal/foo" in projects:
        assert set(projects) == {
            "petal/foo",
            "vendor/foo",
            "fuchsia",
            "integration",
        }
        petal = projects["petal/foo"]
        vendor = projects["vendor/foo"]
        fuchsia = projects["fuchsia"]
        integration = projects["integration"]

        assert petal.pin == api.jiri.ManifestPin(
            parent="vendor/foo",
            manifest=vendor.path / "manifests" / "petal_foo",
            is_import=False,
        )
        assert vendor.pin == api.jiri.ManifestPin(
            parent="fuchsia",
            manifest=fuchsia.path / "manifests" / "platform",
            is_import=True,
        )
        assert fuchsia.pin == api.jiri.ManifestPin(
            parent="integration",
            manifest=integration.path / "fuchsia" / "stem",
            is_import=True,
        )
        assert integration.pin is None

        api.jiri.update_pin(petal, "new_petal_rev")
        api.jiri.update_pin(vendor, "new_vendor_rev")
        return

    assert set(projects) == {"fuchsia", "integration"}
    fuchsia = projects["fuchsia"]
    integration = projects["integration"]
    assert fuchsia.pin == api.jiri.ManifestPin(
        parent="integration",
        manifest=integration.path / "fuchsia" / "stem",
        is_import=True,
    )
    assert integration.pin is None

    try:
        api.jiri.update_pin(integration, "unused_rev")
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected ValueError for root project")


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("default") + api.post_process(post_process.DropExpectation)

    yield (
        api.test("multi_hop")
        + api.jiri.project_pins(
            [
                {
                    "name": "integration",
                    "remote": "sso://fuchsia/integration",
                },
                {
                    "name": "fuchsia",
                    "remote": "https://fuchsia.googlesource.com/fuchsia",
                    "pin": {
                        "parent": "integration",
                        "manifest": "fuchsia/stem",
                        "is_import": True,
                    },
                },
                {
                    "name": "vendor/foo",
                    "remote": "sso://fuchsia/vendor/foo",
                    "pin": {
                        "parent": "fuchsia",
                        "manifest": "manifests/platform",
                        "is_import": True,
                    },
                },
                {
                    "name": "petal/foo",
                    "remote": "https://fuchsia.googlesource.com/petal/foo",
                    "pin": {
                        "parent": "vendor/foo",
                        "manifest": "manifests/petal_foo",
                        "is_import": False,
                    },
                },
            ]
        )
        + api.post_process(
            post_process.StepCommandContains,
            "jiri edit",
            [
                "-project",
                "petal/foo=new_petal_rev",
                "[START_DIR]/fuchsia/vendor/foo/manifests/petal_foo",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "jiri edit (2)",
            [
                "-import",
                "vendor/foo=new_vendor_rev",
                "[START_DIR]/fuchsia/manifests/platform",
            ],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("duplicate_project_name", status="INFRA_FAILURE")
        + api.jiri.project_pins(
            [
                {
                    "name": "integration",
                    "remote": "sso://fuchsia/integration",
                },
                {
                    "name": "dup",
                    "path": "[START_DIR]/fuchsia/dup_a",
                    "remote": "https://fuchsia.googlesource.com/a/dup",
                    "pin": {
                        "parent": "integration",
                        "manifest": "manifests/a",
                    },
                },
                {
                    "name": "dup",
                    "path": "[START_DIR]/fuchsia/dup_b",
                    "remote": "https://fuchsia.googlesource.com/b/dup",
                    "pin": {
                        "parent": "integration",
                        "manifest": "manifests/b",
                    },
                },
            ]
        )
        + api.post_process(post_process.DropExpectation)
    )
