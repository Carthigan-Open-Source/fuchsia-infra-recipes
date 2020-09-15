# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

PROPERTIES = {
    "experimental.resultstore": Property(
        help="Enables uploading test results to resultstore",
        param_name="resultstore",
        kind=bool,
        default=False,
    ),
    "experimental.partial_checkout": Property(
        help="Enables using a partial git cache",
        param_name="partial_checkout",
        kind=bool,
        default=False,
    ),
    "experimental.packfile_offload": Property(
        help="Enables fetching git packfiles from CDN if available",
        param_name="packfile_offload",
        kind=bool,
        default=False,
    ),
}
