# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import GerritAutoSubmitApi as API
from .test_api import GerritAutoSubmitTestApi as TEST_API

DEPS = [
    "fuchsia/builder_state",
    "fuchsia/gerrit",
    "fuchsia/git",
    "fuchsia/tree_status",
    "fuchsia/utils",
    "recipe_engine/buildbucket",
    "recipe_engine/change_verifier",
    "recipe_engine/cv",
    "recipe_engine/json",
    "recipe_engine/luci_config",
    "recipe_engine/properties",
    "recipe_engine/proto",
    "recipe_engine/random",
    "recipe_engine/step",
    "recipe_engine/time",
    "recipe_engine/url",
]

__all__ = ["API", "DEPS", "TEST_API"]
