# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from google.protobuf import json_format as jsonpb

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
)
from RECIPE_MODULES.recipe_engine import properties as properties_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket_util: buildbucket_util_module.API
    checkout: checkout_module.API
    properties: properties_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API


def RunSteps(api: DEPS):
    checkout = api.checkout.fuchsia_with_options(
        manifest="flower",
        remote="https://fuchsia.googlesource.com/integration",
    )
    assert checkout.clang_toolchain_dir
    checkout.clang_toolchain_dir = ""
    assert checkout.gcc_toolchain_dir
    assert checkout.qemu_dir
    assert checkout.rust_toolchain_dir
    assert checkout.pgo_profile_path
    checkout.pgo_profile_path = ""


def GenTests(api: TEST_DEPS):
    yield api.buildbucket_util.test("default") + api.properties(
        **{
            "$fuchsia/checkout": {
                "clang_toolchain": {"cas_digest": "abc"},
                "gcc_toolchain": {"cas_digest": "def"},
                "qemu": {"cas_digest": "ghi"},
                "rust_toolchain": {"cipd_version": "git_revision:deadbeef"},
                "pgo_profile": {"cas_digest": "jkl"},
                "gitiles_commit": jsonpb.MessageToDict(
                    common_pb2.GitilesCommit(
                        host="fuchsia.googlesource.com",
                        project="foo",
                        id="deadbeef",
                    )
                ),
            }
        },
    )
