# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import GoApi as API

DEPS = [
    "fuchsia/cipd_ensure",
    "fuchsia/linux_sdk",
    "recipe_engine/context",
    "recipe_engine/platform",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS"]
