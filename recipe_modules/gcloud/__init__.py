# Copyright 2019 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import GCloudApi as API
from .test_api import GCloudTestApi as TEST_API

DEPS = [
    "fuchsia/cipd_ensure",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS", "TEST_API"]
