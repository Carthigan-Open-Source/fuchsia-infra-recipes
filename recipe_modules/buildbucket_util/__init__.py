# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from . import api as _api
from . import test_api as _test_api

DEPS = [
    "fuchsia/gerrit",
    "fuchsia/utils",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/led",
    "recipe_engine/properties",
    "recipe_engine/step",
    "recipe_engine/time",
]

API = _api.BuildbucketUtilApi
TEST_API = _test_api.BuildbucketUtilTestApi
