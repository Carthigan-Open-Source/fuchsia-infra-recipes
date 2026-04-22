# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import CasUtilApi as API

DEPS = [
    "fuchsia/utils",
    "recipe_engine/cas",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS"]
