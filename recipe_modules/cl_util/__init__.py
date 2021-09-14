# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/display_util",
    "fuchsia/ensure_tool",
    "recipe_engine/buildbucket",
    "recipe_engine/proto",
    "recipe_engine/step",
]
