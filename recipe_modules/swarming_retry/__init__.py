# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import RetrySwarmingApi as API
from .test_api import FuchsiaSwarmingRetryTestApi as TEST_API

DEPS = [
    "fuchsia/utils",
    "recipe_engine/context",
    "recipe_engine/path",
    "recipe_engine/step",
    "recipe_engine/swarming",
]

__all__ = ["API", "DEPS", "TEST_API"]
