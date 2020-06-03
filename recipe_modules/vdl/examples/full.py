# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/vdl",
]


def RunSteps(api):
    assert api.vdl.vdl_path
    assert api.vdl.aemu_path
    assert api.vdl.get_image_paths(sdk_version="0.20200101.0.1")
    assert api.vdl.create_device_proto(horizontal_resolution=10)
    api.vdl.device_proto_path


def GenTests(api):
    yield api.test("ensure_vdl")
