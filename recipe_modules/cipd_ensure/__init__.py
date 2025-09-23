# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from . import api as _api
from . import test_api as _test_api

DEPS = [
    "recipe_engine/cipd",
    "recipe_engine/file",
    "recipe_engine/futures",
    "recipe_engine/proto",
    "recipe_engine/step",
]

API = _api.CIPDEnsureApi
TEST_API = _test_api.CIPDEnsureTestApi
