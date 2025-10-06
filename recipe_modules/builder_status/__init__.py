# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import BuilderStatusApi as API
from .test_api import BuilderStatusTestApi as TEST_API

DEPS = [
    "fuchsia/buildbucket_util",
    "recipe_engine/buildbucket",
    "recipe_engine/luci_config",
]

__all__ = ["API", "DEPS", "TEST_API"]
