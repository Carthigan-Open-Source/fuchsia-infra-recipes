# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import CIPDEnsureApi as API
from .test_api import CIPDEnsureTestApi as TEST_API

DEPS = [
    "recipe_engine/cipd",
    "recipe_engine/file",
    "recipe_engine/futures",
    "recipe_engine/proto",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS", "TEST_API"]
