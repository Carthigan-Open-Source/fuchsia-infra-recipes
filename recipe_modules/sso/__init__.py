# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.recipe_modules.fuchsia.sso import properties

DEPS = [
    "fuchsia/git",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = properties.InputProperties
