# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for running agents in infrastructure."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.fuchsia.agent import InputProperties

from RECIPE_MODULES.fuchsia import (
    checkout as checkout_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    file as file_module,
    path as path_module,
    properties as properties_module,
    resultdb as resultdb_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    checkout: checkout_module.API
    context: context_module.API
    file: file_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    resultdb: resultdb_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
        attributes=props.checkout_attributes,
    )
    clang_bin_dir = (
        checkout.root_dir / "prebuilt" / "third_party" / "clang" / "linux-x64" / "bin"
    )
    jiri_bin_dir = checkout.root_dir / ".jiri_root" / "bin"

    shims_dir = api.path.cleanup_dir.joinpath("toolchain_shims")
    api.file.ensure_directory("ensure toolchain shims dir", shims_dir)

    shims = {
        "ar": clang_bin_dir / "llvm-ar",
        "nm": clang_bin_dir / "llvm-nm",
        "ld": clang_bin_dir / "ld.lld",
        "cc": clang_bin_dir / "clang",
        "gcc": clang_bin_dir / "clang",
        "g++": clang_bin_dir / "clang++",
    }
    for name, target in shims.items():
        api.file.symlink(f"symlink {name}", target, shims_dir / name)

    with api.context(
        cwd=checkout.root_dir,
        env={"CC": str(clang_bin_dir / "clang"), "AR": str(shims_dir / "ar")},
        env_prefixes={"PATH": [shims_dir, clang_bin_dir, jiri_bin_dir]},
    ):
        cmd = [checkout.root_dir / props.script]
        if props.model:
            cmd.extend(["--model", props.model])
        if props.tags:
            cmd.extend(["--tags", props.tags])
        api.step(
            "run " + props.script,
            api.resultdb.wrap(cmd, require_build_inv=False),
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(
        manifest: str = "minimal",
        remote: str = "https://fuchsia.googlesource.com/manifest",
        checkout_attributes: Sequence[str] | None = None,
        model: str | None = None,
        tags: str | None = None,
        **kwargs: Any,
    ) -> recipe_test_api.TestData:
        return api.properties(
            InputProperties(
                manifest=manifest,
                remote=remote,
                script="foo.sh",
                checkout_attributes=checkout_attributes or [],
                model=model,
                tags=tags,
                **kwargs,
            )
        )

    yield (api.test("basic") + properties())
    yield (
        api.test("with_model_and_tags")
        + properties(model="gemini-3.5-flash", tags="self-test")
    )
