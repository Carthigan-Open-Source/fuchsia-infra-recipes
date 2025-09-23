# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from . import api as _api
from . import test_api as _test_api

DEPS = [
    "fuchsia/builder_state",
    "fuchsia/gerrit",
    "fuchsia/tree_status",
    "fuchsia/utils",
    "recipe_engine/buildbucket",
    "recipe_engine/change_verifier",
    "recipe_engine/cv",
    "recipe_engine/json",
    "recipe_engine/luci_config",
    "recipe_engine/properties",
    "recipe_engine/random",
    "recipe_engine/step",
    "recipe_engine/time",
    "recipe_engine/url",
]

API = _api.GerritAutoSubmitApi
TEST_API = _test_api.GerritAutoSubmitTestApi
