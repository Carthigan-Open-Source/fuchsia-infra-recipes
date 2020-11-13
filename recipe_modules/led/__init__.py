# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from RECIPE_MODULES.recipe_engine.led import DEPS as original_deps

DEPS = ["recipe_engine/%s" % dep for dep in original_deps] + [
    "recipe_engine/properties",
]
