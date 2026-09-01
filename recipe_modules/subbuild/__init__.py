# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import SubbuildApi as API
from .test_api import SubbuildTestApi as TEST_API

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/gce_disk_manager",
    "fuchsia/gcloud",
    "fuchsia/utils",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/led",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
    "recipe_engine/swarming",
]

__all__ = ["API", "DEPS", "TEST_API"]
