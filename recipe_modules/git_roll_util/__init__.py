# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from . import api as _api

DEPS = [
    "fuchsia/gerrit",
    "fuchsia/git",
    "fuchsia/gitiles",
    "fuchsia/roll_commit_message",
    "fuchsia/sso",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/step",
]

API = _api.GitRepoRollerApi
