# Copyright 2022 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import TomlApi as API

DEPS = [
    "recipe_engine/json",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS"]
