# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import CIPDUtilApi as API

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/cas_util",
    "recipe_engine/cipd",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/scheduler",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS"]
