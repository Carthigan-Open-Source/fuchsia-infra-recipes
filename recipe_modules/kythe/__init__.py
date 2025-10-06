# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import KytheApi as API
from .test_api import KytheTestApi as TEST_API

DEPS = [
    "fuchsia/docker",
    "fuchsia/gsutil",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS", "TEST_API"]
