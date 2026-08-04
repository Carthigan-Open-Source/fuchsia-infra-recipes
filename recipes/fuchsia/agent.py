# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for running agents in infrastructure."""

from __future__ import annotations

from PB.recipes.fuchsia.fuchsia.agent import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/checkout",
    "fuchsia/raw_result",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/resultdb",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api, props):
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


def GenTests(api):
    def properties(
        manifest="minimal",
        remote="https://fuchsia.googlesource.com/manifest",
        checkout_attributes=None,
        model=None,
        tags=None,
        **kwargs,
    ):
        return api.properties(
            manifest=manifest,
            remote=remote,
            script="foo.sh",
            checkout_attributes=checkout_attributes or [],
            model=model,
            tags=tags,
            **kwargs,
        )

    yield (api.test("basic") + properties())
    yield (
        api.test("with_model_and_tags")
        + properties(model="gemini-3.5-flash", tags="self-test")
    )
