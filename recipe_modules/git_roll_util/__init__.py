# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import GitRepoRollerApi as API

DEPS = [
    "fuchsia/baking_delay",
    "fuchsia/gerrit",
    "fuchsia/git",
    "fuchsia/gitiles",
    "fuchsia/roll_commit_message",
    "fuchsia/sso",
    "fuchsia/utils",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/step",
    "recipe_engine/time",
]

__all__ = ["API", "DEPS"]
