# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import TestingRequestsApi as API
from .test_api import FuchsiaTestingRequestsTestApi as TEST_API

DEPS = [
    "fuchsia/artifacts",
    "fuchsia/cas_util",
    "fuchsia/cipd_ensure",
    "fuchsia/emu",
    "fuchsia/gce",
    "fuchsia/nsjail",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/file",
    "recipe_engine/futures",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/step",
    "recipe_engine/swarming",
]

__all__ = ["API", "DEPS", "TEST_API"]
