# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import ValidateLucicfgApi as API
from .test_api import ValidateLucicfgTestApi as TEST_API

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/utils",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/defer",
    "recipe_engine/file",
    "recipe_engine/luci_config",
    "recipe_engine/path",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS", "TEST_API"]
