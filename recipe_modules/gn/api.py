# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

GN_CIPD_PATH = "gn/gn/${platform}"
GN_CIPD_VERSION = "git_revision:222ae505623476f08fd5db3544d7a9e6a0b50472"


class GNApi(recipe_api.RecipeApi):
    """APIs for interacting with GN build systems.

    NOTE: Recipes that use the Fuchsia build system should use the
    `build` recipe module, which uses `fint` instead of running GN and
    Ninja directly. Only recipes that build code outside of a Fuchsia
    checkout should use this `gn` module.
    """

    def __call__(self, *args, **kwargs):
        name = kwargs.pop("name", "gn " + args[0])
        cmd = [self._gn_path()]
        return self.m.step(name, cmd + list(args or []), **kwargs)

    def _gn_path(self):
        return self.m.cipd.ensure_tool(GN_CIPD_PATH, GN_CIPD_VERSION)
