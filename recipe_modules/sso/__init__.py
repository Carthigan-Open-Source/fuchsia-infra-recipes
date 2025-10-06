# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipe_modules.fuchsia.sso.properties import InputProperties

from .api import SSOApi as API
from .test_api import SsoTestApi as TEST_API

DEPS = [
    "fuchsia/git",
    "recipe_engine/step",
]

PROPERTIES = InputProperties

__all__ = ["API", "DEPS", "PROPERTIES", "TEST_API"]
