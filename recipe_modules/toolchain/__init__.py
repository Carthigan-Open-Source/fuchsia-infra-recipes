# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from . import api as _api

DEPS = [
    "fuchsia/git",
    "fuchsia/python3",
    "recipe_engine/buildbucket",
    "recipe_engine/cas",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/raw_io",
    "recipe_engine/scheduler",
    "recipe_engine/step",
    "recipe_engine/swarming",
]

API = _api.ToolchainApi
