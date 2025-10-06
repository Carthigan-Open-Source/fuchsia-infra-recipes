# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import FxtApi as API
from .test_api import FxtTestApi as TEST_API

DEPS = [
    "fuchsia/cipd_ensure",
    "recipe_engine/json",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS", "TEST_API"]
