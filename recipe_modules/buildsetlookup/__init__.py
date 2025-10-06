# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import BuildSetLookupApi as API

DEPS = [
    "fuchsia/cipd_ensure",
    "recipe_engine/raw_io",
    "recipe_engine/step",
    "recipe_engine/time",
]

__all__ = ["API", "DEPS"]
