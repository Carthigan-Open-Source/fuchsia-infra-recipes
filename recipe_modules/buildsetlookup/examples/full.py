# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/buildsetlookup",
    "recipe_engine/path",
    "recipe_engine/raw_io",
]


def RunSteps(api):
    api.buildsetlookup(
        step_name="test",
        builder="fuchsia/ci/garnet-x64-qemu_kvm",
        buildset="commit/gitiles/fuchsia.googlesource.com/topaz/+/e3127e0bd6d57da7a5959ee70eb0a396590e6d53",
        # Buildbucket SUCCESS status is 12.
        build_status=12,
        retries=1,
        interval=30,
    )


def GenTests(api):
    yield (api.test("retry_into_success") + api.step_data("test", retcode=1))
    yield (
        api.test("retry_multi_failure")
        + api.step_data("test", retcode=1)
        + api.step_data("test (2)", retcode=1)
    )
