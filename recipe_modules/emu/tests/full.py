# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import emu as emu_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    emu: emu_module.API


def RunSteps(api: DEPS) -> None:
    api.emu.is_emulator_type("AEMU")
    api.emu.is_emulator_type("crosvm")
    api.emu.is_emulator_type("QEMU")


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("default")
