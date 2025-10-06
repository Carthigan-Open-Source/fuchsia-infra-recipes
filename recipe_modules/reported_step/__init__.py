# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import ReportedStepApi as API

DEPS = [
    "recipe_engine/buildbucket",
    "recipe_engine/proto",
    "recipe_engine/raw_io",
    "recipe_engine/resultdb",
    "recipe_engine/runtime",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS"]
