# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

PROPERTIES = {
    'experimental.builder_tester':
        Property(
            help='Enables the builder_tester feature',
            param_name='builder_tester',
            kind=bool,
            default=False,
        ),
    'experimental.resultstore':
        Property(
            help='Enables uploading test results to resultstore',
            param_name='resultstore',
            kind=bool,
            default=False,
        ),
    'experimental.host_driven':
        Property(
            help='Enables the host-driven testing feature',
            param_name='host_driven',
            kind=bool,
            default=False,
        ),
    'experimental.upload_test_outputs':
        Property(
            help='Enables storing test outputs in GCS',
            param_name='upload_test_outputs',
            kind=bool,
            default=False,
        ),
    'experimental.serial_log':
        Property(
            help='Enables DUT serial log output',
            param_name='serial_log',
            kind=bool,
            default=False,
        ),
}
