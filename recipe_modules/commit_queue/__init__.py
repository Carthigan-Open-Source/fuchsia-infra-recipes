# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.go.chromium.org.luci.cq.api.config.v2 import cq as cq_pb2

DEPS = [
    "recipe_engine/path",
    "recipe_engine/service_account",
    "recipe_engine/step",
    "recipe_engine/url",
]
