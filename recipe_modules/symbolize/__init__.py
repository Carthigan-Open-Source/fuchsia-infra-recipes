# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import SymbolizeApi as API

DEPS = [
    "fuchsia/python3",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS"]
