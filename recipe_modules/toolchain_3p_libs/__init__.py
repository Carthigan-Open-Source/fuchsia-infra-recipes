# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import Toolchain3PLibsApi as API

DEPS = [
    "fuchsia/cmake",
    "fuchsia/git",
    "fuchsia/git_checkout",
    "fuchsia/make",
    "fuchsia/ninja",
    "fuchsia/platform_util",
    "fuchsia/toolchain",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS"]
