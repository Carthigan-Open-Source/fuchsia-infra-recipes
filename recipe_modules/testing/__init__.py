# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import TestingApi as API
from .test_api import FuchsiaTestTestApi as TEST_API

DEPS = [
    "fuchsia/build",
    "fuchsia/buildbucket_util",
    "fuchsia/catapult",
    "fuchsia/emu",
    "fuchsia/gsutil",
    "fuchsia/swarming_retry",
    "fuchsia/symbolize",
    "fuchsia/testing_requests",
    "fuchsia/testsharder",
    "fuchsia/utils",
    "recipe_engine/archive",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/resultdb",
    "recipe_engine/step",
    "recipe_engine/swarming",
    "recipe_engine/url",
]

__all__ = ["API", "DEPS", "TEST_API"]
