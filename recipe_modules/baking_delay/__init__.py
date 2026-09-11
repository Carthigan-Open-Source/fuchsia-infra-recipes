# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import BakingDelayApi as API

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/gcloud",
    "fuchsia/git",
    "fuchsia/gitiles",
    "fuchsia/sso",
    "recipe_engine/buildbucket",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/raw_io",
    "recipe_engine/step",
    "recipe_engine/time",
]

__all__ = ["API", "DEPS"]
