# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.lucictx import sections as sections_pb2

from RECIPE_MODULES.fuchsia import (
    ninja as ninja_module,
    resultdb_util as resultdb_util_module,
)
from RECIPE_MODULES.recipe_engine import context as context_module, path as path_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    ninja: ninja_module.API
    path: path_module.API
    resultdb_util: resultdb_util_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    context: context_module.TEST_API


def RunSteps(api: DEPS) -> None:
    build_dir = api.path.start_dir
    api.resultdb_util.resultdb_filename  # noqa: B018
    with api.resultdb_util.upload_to_resultdb(build_dir):
        api.ninja(
            "tests",
            [
                "check-clang",
                "check-llvm",
                "check-lld",
            ],
            build_dir=build_dir,
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    luci_context = api.context.luci_context(
        realm=sections_pb2.Realm(name="proj:realm"),
        resultdb=sections_pb2.ResultDB(
            current_invocation=sections_pb2.ResultDBInvocation(
                name="invocations/inv",
                update_token="token",
            ),
            hostname="rdbhost",
        ),
    )
    yield api.test("basic") + luci_context
    yield (
        api.test("upload_failure") + luci_context + api.step_data("resultdb", retcode=1)
    )
