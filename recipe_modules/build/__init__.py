# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.recipe_modules.fuchsia.build.properties import InputProperties

DEPS = [
    "fuchsia/bqupload",
    "fuchsia/buildbucket_util",
    "fuchsia/cache",
    "fuchsia/experimental",
    "fuchsia/goma",
    "fuchsia/gsutil",
    "fuchsia/macos_sdk",
    "fuchsia/nullcontext",
    "fuchsia/recipe_testing",
    "fuchsia/status_check",
    "fuchsia/tar",
    "fuchsia/testsharder",
    "fuchsia/upload",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/isolated",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/properties",
    "recipe_engine/proto",
    "recipe_engine/python",
    "recipe_engine/raw_io",
    "recipe_engine/step",
    "recipe_engine/swarming",
]

PROPERTIES = InputProperties
