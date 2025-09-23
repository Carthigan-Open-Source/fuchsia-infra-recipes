# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipe_modules.fuchsia.bisector.properties import InputProperties

from . import api as _api
from . import test_api as _test_api

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/builder_state",
    "fuchsia/builder_status",
    "fuchsia/gerrit",
    "fuchsia/gitiles",
    "recipe_engine/buildbucket",
    "recipe_engine/defer",
    "recipe_engine/luci_config",
    "recipe_engine/random",
    "recipe_engine/step",
    "recipe_engine/time",
]

PROPERTIES = InputProperties

API = _api.BisectorApi
TEST_API = _test_api.BisectorTestApi
