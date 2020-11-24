# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api


class GNApi(recipe_api.RecipeApi):
    """APIs for interacting with build systems.

    Clients must call set_path before using this module, to point to the
    prebuilt GN binary.
    """

    def __init__(self, *args, **kwargs):
        super(GNApi, self).__init__(*args, **kwargs)
        self._exe = None

    def __call__(self, *args, **kwargs):
        assert self._exe, "missing executable. Did you call set_path?"
        name = kwargs.pop("name", "gn " + args[0])
        cmd = [self._exe]
        return self.m.step(name, cmd + list(args or []), **kwargs)

    def gen(self, args):
        """Run `gn gen`.

        Args:
            args (seq(str)): Sequence of `gn gen` arguments.
        """
        step_test_data = lambda: self.m.raw_io.test_api.stream_output(
            "Done. Made 123 targets from 45 files in 678ms\n"
        )
        step = self(
            "gen",
            *args,
            ok_ret="any",
            stdout=self.m.raw_io.output(),
            step_test_data=step_test_data
        )
        step.presentation.logs["stdout"] = step.stdout
        if step.retcode:
            step.presentation.status = self.m.step.FAILURE
            raise self.m.step.StepFailure(
                self.m.buildbucket_util.summary_message(
                    step.stdout,
                    "(failure summary truncated, see `gn gen` stdout for full "
                    "failure details)",
                )
            )

    def set_path(self, path):
        """Sets the path to the GN executable."""
        self._exe = path
