# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from . import api as _api
from . import test_api as _test_api

DEPS = [
    "fuchsia/buildbucket_util",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/defer",
    "recipe_engine/file",
    "recipe_engine/luci_config",
    "recipe_engine/path",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

API = _api.ValidateLucicfgApi
TEST_API = _test_api.ValidateLucicfgTestApi
