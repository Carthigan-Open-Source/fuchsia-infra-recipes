# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe module for running Flapjack static analysis."""

from __future__ import annotations

from .api import FlapjackApi as API

DEPS = [
    "fuchsia/checkout",
    "fuchsia/git",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/findings",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS"]
