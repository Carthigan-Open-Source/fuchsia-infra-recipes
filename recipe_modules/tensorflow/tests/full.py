# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import tensorflow as tensorflow_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    tensorflow: tensorflow_module.API


def RunSteps(api: DEPS):
    assert api.tensorflow.path
    assert api.tensorflow.aot_compiler
    assert api.tensorflow.vpython_spec


def GenTests(api: recipe_test_api.RecipeTestApi):
    yield api.test("basic")
