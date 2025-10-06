# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipe_modules.fuchsia.windows_sdk import windows_sdk

from .api import WindowsSDKApi as API

DEPS = [
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/runtime",
    "recipe_engine/step",
]

PROPERTIES = windows_sdk.InputProperties

__all__ = ["API", "DEPS", "PROPERTIES"]
