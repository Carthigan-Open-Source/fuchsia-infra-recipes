# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipe_modules.fuchsia.resultstore.properties import InputProperties

from .api import ResultStoreApi as API

DEPS = [
    "recipe_engine/context",
    "recipe_engine/file",
]

PROPERTIES = InputProperties

__all__ = ["API", "DEPS", "PROPERTIES"]
