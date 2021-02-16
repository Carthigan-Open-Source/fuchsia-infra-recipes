# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

import textwrap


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
            go_cmd = [self.go_executable]
            step = self.m.step(
                name,
                go_cmd + list(args or []),
                stdout=self.m.raw_io.output(),
                ok_ret="any",
                **kwargs
            )
            step.presentation.logs["stdout"] = step.stdout
            if step.retcode:
                step.presentation.status = self.m.step.FAILURE
                raise self.m.step.StepFailure(
                    self.m.buildbucket_util.summary_message(
                        step.stdout,
                        "(failure summary truncated, see `%s` stdout for full "
                        "failure details)" % name,
                    )
                )
            return step

    def _ensure(self):
        """Ensures that go distribution is installed."""
        if self._go_dir:
            return

        with self.m.step.nest("ensure go"):
            with self.m.context(infra_steps=True):
                pkgs = self.m.cipd.EnsureFile()
                # The `fuchsia/go` CIPD package contains the Fuchsia fork of
                # the Go toolchain and is therefore aware of Fuchsia as valid
                # GOOS value.
                pkgs.add_package("fuchsia/go/${platform}", "latest")
                self._go_dir = self.m.path["start_dir"].join("cipd", "go")
                self.m.cipd.ensure(self._go_dir, pkgs)

    @property
    def go_root(self):
        self._ensure()
        return self._go_dir

    @property
    def go_executable(self):
        return self.m.path.join(self._go_dir, "bin", "go")

    def inline(self, program, add_go_log=True, **kwargs):
        """Run an inline Go program as a step.

        Program is output to a temp file and run when this step
        executes.
        """
        program = textwrap.dedent(program)

        try:
            self("run", self.m.raw_io.input(program, ".go"), **kwargs)
        finally:
            result = self.m.step.active_result
            if result and add_go_log:
                result.presentation.logs["go.inline"] = program.splitlines()

        return result
