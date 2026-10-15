# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import nsjail as nsjail_module
from RECIPE_MODULES.recipe_engine import (
    path as path_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    nsjail: nsjail_module.API
    path: path_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    raw_io: raw_io_module.TEST_API


def RunSteps(api: DEPS) -> None:
    assert api.nsjail.tool_metadata
    cmd = api.nsjail.sandboxed_cmd(
        ["/bin/bash"],
        env={"HOME": "$tmpdir"},
        symlinks={"/usr/bin/bash": "/usr/bin/sh"},
        ro_mounts=[
            str(api.path.cache_dir / "incremental"),
            "/dev/urandom",
            "/usr/bin/openssl",
            "/first/level/second",
            "/first/level",
        ],
        rw_mounts=[str(api.path.cache_dir)],
        use_linux_tools=True,
        use_luci_git=True,
    )
    api.step(
        "sandboxed step",
        cmd,
        ok_ret="any",
        timeout=60,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("default") + api.step_data(
        "find all git binaries",
        stdout=api.raw_io.output_text("/b/s/w/ir/cipd_bin_packages/bin/git"),
    )
