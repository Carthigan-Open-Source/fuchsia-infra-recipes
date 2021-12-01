# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.recipe_modules.fuchsia.gerrit_auto_submit.properties import InputProperties

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/builder_state",
    "fuchsia/gerrit",
    "fuchsia/tree_status",
    "recipe_engine/json",
    "recipe_engine/service_account",
    "recipe_engine/step",
    "recipe_engine/time",
    "recipe_engine/url",
]

PROPERTIES = InputProperties
