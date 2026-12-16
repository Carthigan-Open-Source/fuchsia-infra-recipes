# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api, step_data

if TYPE_CHECKING:
    from . import DEPS

CATAPULT_URL = "https://chromeperf.appspot.com"


class CatapultApi(recipe_api.RecipeApi):
    """CatapultApi provides support for the Catapult infra tool."""

    m: DEPS

    @property
    def _catapult(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/infra/catapult/${platform}",
        )

    def upload_test_outputs(self, output_dir: config_types.Path) -> None:
        """Uploads test outputs to Catapult from a specified directory.

        Uploads only Catapult HistogramSet JSON files with the expected catapult
        extension (.catapult_json)

        Args:
            output_dir (Path): A directory containing catapult files produced by
                the tests.
        """
        for filepath in self.m.file.glob_paths(
            "locate catapult files",
            output_dir,
            pattern=self.m.path.join("**", "*.catapult_json"),
            test_data=["benchmark.catapult_json"],
        ):
            basename = self.m.path.basename(filepath)
            with self.m.step.nest(f"upload {basename}"):
                self._run("upload", "-url", CATAPULT_URL, "-timeout", "60s", filepath)

    def _run(
        self, subcommand: str, *flags: str | config_types.Path, **kwargs: Any
    ) -> step_data.StepData:
        """Return a catapult command step.

        Args:
            subcommand (str): The Catapult CLI command to run; e.g.
                'make_histogram' or 'update'.
            flags (seq(str)): Flags to pass to the subcommand.
            kwargs (dict): Passed through to api.step().
        """
        kwargs.setdefault("infra_step", True)
        cmd = [self._catapult, subcommand]
        cmd.extend(flags)
        with self.m.context(infra_steps=True):
            return self.m.step("catapult " + subcommand, cmd, **kwargs)
