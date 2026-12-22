# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, cast

from recipe_engine import config_types, recipe_api, recipe_test_api, step_data

if TYPE_CHECKING:
    from . import DEPS


class LKGApi(recipe_api.RecipeApi):
    """APIs for retrieving last-known-good entities."""

    m: DEPS

    def revision(
        self,
        step_name: str,
        builders: Iterable[str],
        gitiles_ref: str | None = None,
        search_range: int = 100,
        test_data: str | None = None,
    ) -> str:
        """Get the last-known-good revision for a set of builders.

        Args:
          step_name (str): Name of the step.
          builders (seq(str)): A sequence of fully-qualified buildbucket
            builder names.
          gitiles_ref (str): If specified, filter by this gitiles ref, e.g.
            refs/heads/main.
          search_range (int): Number of builds per builder to search.

        Returns:
          str: Last-known-good revision.
        """
        args = ["revision", "-search-range", search_range]
        for builder in builders:
            args += ["-builder", builder]
        return self._run(
            step_name,
            args,
            gitiles_ref=gitiles_ref,
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.raw_io.test_api
            ).stream_output_text(test_data),
        ).stdout.strip()

    def build(
        self,
        step_name: str,
        builder: str,
        gitiles_ref: str | None = None,
        test_data: str | None = None,
    ) -> str:
        """Get the last-known-good buildbucket ID for a builder.

        Args:
          step_name (str): Name of the step.
          builder (str): A fully-qualified buildbucket builder name.
          gitiles_ref (str): If specified, filter by this gitiles ref, e.g.
            refs/heads/main.

        Returns:
          str: Last-known-good buildbucket build ID.
        """
        args = ["build", "-builder", builder]
        return self._run(
            step_name,
            args,
            gitiles_ref=gitiles_ref,
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.raw_io.test_api
            ).stream_output_text(test_data),
        ).stdout.strip()

    def _run(
        self,
        step_name: str,
        args: list[Any],
        gitiles_ref: str | None,
        step_test_data: Callable[[], recipe_test_api.StepTestData] | None = None,
    ) -> step_data.StepData:
        cmd = [self._lkg_tool]
        cmd += args
        if gitiles_ref:
            cmd += ["-gitiles-ref", gitiles_ref]
        return self.m.step(
            step_name,
            cmd,
            stdout=self.m.raw_io.output_text(),
            step_test_data=step_test_data,
        )

    @property
    def _lkg_tool(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/infra/lkg/${platform}",
        )
