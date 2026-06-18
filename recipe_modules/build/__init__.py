# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import FuchsiaBuildApi as API
from .test_api import FuchsiaBuildTestApi as TEST_API

DEPS = [
    "fuchsia/artifacts",
    "fuchsia/binary_size",
    "fuchsia/buildbucket_util",
    "fuchsia/buildproxywrap",
    "fuchsia/cache",
    "fuchsia/cas_util",
    "fuchsia/checkout",
    "fuchsia/gerrit",
    "fuchsia/gsutil",
    "fuchsia/macos_sdk",
    "fuchsia/nsjail",
    "fuchsia/rbe",
    "fuchsia/recipe_testing",
    "fuchsia/reported_step",
    "fuchsia/resultstore",
    "fuchsia/testsharder",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/proto",
    "recipe_engine/raw_io",
    "recipe_engine/step",
    "recipe_engine/swarming",
]

__all__ = ["API", "DEPS", "TEST_API"]
