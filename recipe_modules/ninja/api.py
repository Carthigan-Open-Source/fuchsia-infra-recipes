# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import functools

from recipe_engine import recipe_api

NINJA_CIPD_PACKAGE = "fuchsia/third_party/ninja/${platform}"
NINJA_CIPD_VERSION = "integration"

# [finished actions/remaining actions](running actions)
DEFAULT_NINJA_STATUS = "[%%f/%%t](%%r) "


class NinjaApi(recipe_api.RecipeApi):
    """APIs for interacting with Ninja.

    NOTE: Recipes that use the Fuchsia build system should use the
    `build` recipe module, which uses `fint` instead of running GN and
    Ninja directly. Only recipes that build code outside of a Fuchsia
    checkout should use this `ninja` module.
    """

    def __call__(
        self, step_name, ninja_args, ninja_status=DEFAULT_NINJA_STATUS, **kwargs
    ):
        ninja_path = self.path

        step_test_data = lambda: self.m.raw_io.test_api.output_text(
            "[1/1](1) CXX a.o\nerror info\n"
        )

        with self.m.context(env={"NINJA_STATUS": ninja_status}):
            ninja_step_result = self.m.step(
                step_name,
                [ninja_path] + ninja_args,
                step_test_data=step_test_data,
                **kwargs,
            )

        return ninja_step_result

    @functools.cached_property
    def path(self):
        return self.m.cipd.ensure_tool(NINJA_CIPD_PACKAGE, NINJA_CIPD_VERSION)

    def add_package_path(self, pkgs):
        """Add ninja to the PATH for recipe steps.

        Usage:
          pkgs = api.cipd.EnsureFile()
          api.ninja.add_package_path(pkgs)

        Args:
          pkgs: the result of api.cipd.EnsureFile()
        """
        pkgs.add_package(
            NINJA_CIPD_PACKAGE,
            NINJA_CIPD_VERSION,
        )
