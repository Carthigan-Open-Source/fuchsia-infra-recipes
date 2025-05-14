# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipe_modules.fuchsia.autocorrelator.properties import InputProperties

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/cipd_ensure",
    "fuchsia/utils",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/raw_io",
    "recipe_engine/runtime",
    "recipe_engine/step",
]

PROPERTIES = InputProperties
