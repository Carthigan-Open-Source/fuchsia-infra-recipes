# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from . import api as _api
from . import test_api as _test_api

DEPS = [
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
]

API = _api.RollCommitMessageApi
TEST_API = _test_api.RollCommitMessageTestApi
