# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from . import api as _api
from . import test_api as _test_api

DEPS = [
    "fuchsia/artifacts",
    "fuchsia/binary_size",
    "fuchsia/buildbucket_util",
    "fuchsia/buildproxywrap",
    "fuchsia/cache",
    "fuchsia/cas_util",
    "fuchsia/gerrit",
    "fuchsia/gsutil",
    "fuchsia/macos_sdk",
    "fuchsia/nsjail",
    "fuchsia/rbe",
    "fuchsia/recipe_testing",
    "fuchsia/reported_step",
    "fuchsia/testsharder",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/proto",
    "recipe_engine/step",
    "recipe_engine/swarming",
]

API = _api.FuchsiaBuildApi
TEST_API = _test_api.FuchsiaBuildTestApi
