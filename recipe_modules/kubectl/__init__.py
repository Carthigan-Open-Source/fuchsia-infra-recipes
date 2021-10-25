# Copyright 2019 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/ensure_tool",
    "fuchsia/gcloud",
    "fuchsia/utils",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = {
    "luci_context": Property(from_environ="LUCI_CONTEXT", default=None),
}
