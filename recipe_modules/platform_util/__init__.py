# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import PlatformUtilApi as API

DEPS = [
    "recipe_engine/platform",
]

__all__ = ["API", "DEPS"]
