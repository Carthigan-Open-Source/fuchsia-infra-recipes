# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia.utils import cached_property


class GNApi(recipe_api.RecipeApi):
    """APIs for interacting with GN build systems.

    NOTE: Recipes that use the Fuchsia build system should use the
    `build` recipe module, which uses `fint` instead of running GN and
    Ninja directly. Only recipes that build code outside of a Fuchsia
    checkout should use this `gn` module.
    """

    def __call__(self, *args, **kwargs):
        name = kwargs.pop("name", "gn " + args[0])
        return self.m.step(name, [self._gn_path] + list(args or []), **kwargs)

    @cached_property
    def _gn_path(self):
        return self.m.ensure_tool("gn", self.resource("tool_manifest.json"))
