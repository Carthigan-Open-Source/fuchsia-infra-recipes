# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from . import api as _api

DEPS = [
    "fuchsia/cipd_ensure",
    "recipe_engine/cipd",
    "recipe_engine/path",
    "recipe_engine/step",
]

API = _api.DebugSymbolsApi
