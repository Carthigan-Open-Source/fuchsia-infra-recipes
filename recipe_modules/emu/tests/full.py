# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.go.fuchsia.dev.fuchsia.tools.integration.fint.proto import (
    set_artifacts as fint_set_artifacts_pb2,
)

DEPS = [
    "fuchsia/emu",
]


def RunSteps(api):
    api.emu.is_emulator_type("AEMU")
    api.emu.is_emulator_type("crosvm")
    api.emu.is_emulator_type("QEMU")


def GenTests(api):
    yield api.emu.test("default")
