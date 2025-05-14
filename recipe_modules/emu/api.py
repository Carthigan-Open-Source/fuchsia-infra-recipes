# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from recipe_engine import recipe_api


class EmuApi(recipe_api.RecipeApi):
    def is_emulator_type(self, device_type):
        """Determines if the given device is an emulator.

        Args:
          device_type (str): The device to check.
        """
        return device_type in ["AEMU", "QEMU", "crosvm"]
