# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can
# found in the LICENSE file.

from __future__ import annotations

from .api import ArtifactsApi as API

DEPS = [
    "fuchsia/cipd_ensure",
    "fuchsia/gsutil",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS"]
