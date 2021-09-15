# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/archive",
    "fuchsia/artifacts",
    "fuchsia/emu",
    "fuchsia/experimental",
    "fuchsia/gce",
    "fuchsia/testsharder",
    "fuchsia/zbi",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/step",
    "recipe_engine/swarming",
    "recipe_engine/time",
]
