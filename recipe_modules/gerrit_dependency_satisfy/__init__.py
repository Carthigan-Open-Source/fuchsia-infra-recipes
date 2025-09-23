# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from . import api as _api

DEPS = [
    "fuchsia/gerrit",
    "fuchsia/git",
    "fuchsia/utils",
    "recipe_engine/change_verifier",
    "recipe_engine/cv",
    "recipe_engine/json",
    "recipe_engine/random",
    "recipe_engine/step",
    "recipe_engine/time",
    "recipe_engine/url",
]

API = _api.GerritDependencySatisfyApi
