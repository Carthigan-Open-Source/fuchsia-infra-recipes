# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import DiskUtilApi as API
from .test_api import DiskUtilTestApi as TEST_API

DEPS = [
    "recipe_engine/json",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS", "TEST_API"]
