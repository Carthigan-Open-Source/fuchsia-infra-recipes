# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipe_modules.fuchsia.macos_sdk.properties import InputProperties

from .api import MacOSSDKApi as API

DEPS = [
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/raw_io",
    "recipe_engine/runtime",
    "recipe_engine/step",
    "recipe_engine/time",
    "recipe_engine/version",
]

PROPERTIES = InputProperties

__all__ = ["API", "DEPS", "PROPERTIES"]
