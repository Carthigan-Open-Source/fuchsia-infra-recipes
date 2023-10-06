# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "recipe_engine/properties",
]

from PB.recipe_modules.fuchsia.recipe_wrapper.properties import InputProperties

PROPERTIES = InputProperties
