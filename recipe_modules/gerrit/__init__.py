# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/step",
]

from recipe_engine.recipe_api import Property

PROPERTIES = {
    "gerrit_host": Property(default="https://fuchsia-review.googlesource.com"),
}
