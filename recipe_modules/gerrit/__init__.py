# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import GerritApi as API

DEPS = [
    "fuchsia/cipd_ensure",
    "fuchsia/sso",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/step",
    "recipe_engine/time",
    "recipe_engine/url",
]

__all__ = ["API", "DEPS"]
