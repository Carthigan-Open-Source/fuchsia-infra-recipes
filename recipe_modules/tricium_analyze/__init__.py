# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import TriciumAnalyzeApi as API

DEPS = [
    "fuchsia/gerrit",
    "fuchsia/git",
    "fuchsia/python3",
    "fuchsia/yaml",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/defer",
    "recipe_engine/file",
    "recipe_engine/findings",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/raw_io",
    "recipe_engine/step",
    "recipe_engine/tricium",
]

__all__ = ["API", "DEPS"]
