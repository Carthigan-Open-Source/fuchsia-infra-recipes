# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import RepoApi as API
from .test_api import RepoTestApi as TEST_API

DEPS = [
    "fuchsia/cipd_ensure",
    "fuchsia/git",
    "fuchsia/sso",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

__all__ = ["API", "DEPS", "TEST_API"]
