# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipe_modules.fuchsia.bisector.properties import InputProperties

from .api import BisectorApi as API
from .test_api import BisectorTestApi as TEST_API

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/builder_state",
    "fuchsia/builder_status",
    "fuchsia/gerrit",
    "fuchsia/gitiles",
    "recipe_engine/buildbucket",
    "recipe_engine/defer",
    "recipe_engine/luci_config",
    "recipe_engine/properties",
    "recipe_engine/random",
    "recipe_engine/step",
    "recipe_engine/time",
]

PROPERTIES = InputProperties

__all__ = ["API", "DEPS", "PROPERTIES", "TEST_API"]
