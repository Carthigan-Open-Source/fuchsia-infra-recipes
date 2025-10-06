# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import RollCommitMessageApi as API
from .test_api import RollCommitMessageTestApi as TEST_API

DEPS = [
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
]

__all__ = ["API", "DEPS", "TEST_API"]
