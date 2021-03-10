# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

import textwrap

GO_CIPD_PACKAGE = "infra/3pp/tools/go/${platform}"
GO_CIPD_VERSION = "version:1.16"


class GoApi(recipe_api.RecipeApi):
    """GoApi provides support for Go."""

    def __init__(self, *args, **kwargs):
        super(GoApi, self).__init__(*args, **kwargs)
        self._go_dir = None

    def __call__(self, *args, **kwargs):
        """Return a Go command step."""
        self._ensure()

        name = kwargs.pop("name", "go " + args[0])
        new_env = self.m.context.env
        new_env.setdefault("GOROOT", self._go_dir)

        with self.m.context(env=new_env):
            go_cmd = [self.m.path.join(self._go_dir, "bin", "go")]
            return self.m.step(name, go_cmd + list(args or []), **kwargs)

    def _ensure(self):
        """Ensures that go distribution is installed."""
        if self._go_dir:
            return

        with self.m.step.nest("ensure go"):
            with self.m.context(infra_steps=True):
                pkgs = self.m.cipd.EnsureFile()
                pkgs.add_package(GO_CIPD_PACKAGE, GO_CIPD_VERSION)
                self._go_dir = self.m.path["start_dir"].join("cipd", "go")
                self.m.cipd.ensure(self._go_dir, pkgs)

    @property
    def go_root(self):
        self._ensure()
        return self._go_dir
