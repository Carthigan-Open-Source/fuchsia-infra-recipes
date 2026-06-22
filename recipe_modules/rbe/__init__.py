# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipe_modules.fuchsia.rbe.properties import InputProperties

from .api import RbeApi as API

DEPS = [
    "fuchsia/bqupload",
    "fuchsia/cas_util",
    "fuchsia/cipd_ensure",
    "fuchsia/gce_disk_manager",
    "fuchsia/utils",
    "recipe_engine/buildbucket",
    "recipe_engine/cas",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/properties",
    "recipe_engine/proto",
    "recipe_engine/runtime",
    "recipe_engine/step",
    "recipe_engine/time",
]

PROPERTIES = InputProperties

__all__ = ["API", "DEPS", "PROPERTIES"]
