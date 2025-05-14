# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/emu",
]


def RunSteps(api):
    api.emu.is_emulator_type("AEMU")
    api.emu.is_emulator_type("crosvm")
    api.emu.is_emulator_type("QEMU")


def GenTests(api):
    yield api.emu.test("default")
