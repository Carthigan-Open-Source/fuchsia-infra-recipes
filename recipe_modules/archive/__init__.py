# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/cipd_util",
    "recipe_engine/cas",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/step",
]
