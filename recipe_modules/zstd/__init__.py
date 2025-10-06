# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from .api import ZstdApi as API

DEPS = [
    "fuchsia/cmake",
    "fuchsia/git_checkout",
]

__all__ = ["API", "DEPS"]
