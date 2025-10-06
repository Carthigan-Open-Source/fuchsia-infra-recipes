# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import BuildbucketUtilApi as API
from .test_api import BuildbucketUtilTestApi as TEST_API

DEPS = [
    "fuchsia/gerrit",
    "fuchsia/utils",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/led",
    "recipe_engine/properties",
    "recipe_engine/step",
    "recipe_engine/time",
]

__all__ = ["API", "DEPS", "TEST_API"]
