# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipe_modules.fuchsia.checkout.properties import InputProperties

from . import api as _api
from . import test_api as _test_api

DEPS = [
    "fuchsia/cache",
    "fuchsia/cas_util",
    "fuchsia/gerrit",
    "fuchsia/gerrit_dependency_satisfy",
    "fuchsia/git",
    "fuchsia/gsutil",
    "fuchsia/jiri",
    "fuchsia/release",
    "fuchsia/sso",
    "fuchsia/utils",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/raw_io",
    "recipe_engine/resultdb",
    "recipe_engine/step",
    "recipe_engine/time",
]

PROPERTIES = InputProperties

API = _api.CheckoutApi
TEST_API = _test_api.CheckoutTestApi
