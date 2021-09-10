# Copyright 2019 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/ensure_tool",
    "fuchsia/gcloud",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

from recipe_engine.recipe_api import Property

PROPERTIES = {
    "luci_context": Property(from_environ="LUCI_CONTEXT", default=None),
}
