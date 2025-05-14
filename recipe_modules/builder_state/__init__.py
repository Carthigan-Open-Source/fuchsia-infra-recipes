# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipe_modules.fuchsia.builder_state.properties import InputProperties

DEPS = [
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/step",
]

PROPERTIES = InputProperties
