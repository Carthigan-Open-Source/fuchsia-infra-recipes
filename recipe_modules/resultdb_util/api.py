# Copyright 2024 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from typing import TYPE_CHECKING

from recipe_engine import config_types, recipe_api

if TYPE_CHECKING:
    from . import DEPS

# TODD(fxbug.dev/91157): Restore the file name once
# path length issue is properly fixed.
RESULTDB_FILENAME = "r.j"


class ResultDBUtilApi(recipe_api.RecipeApi):
    m: DEPS

    @property
    def resultdb_filename(self) -> str:
        """Returns the filename of resultdb's JSON output."""
        return RESULTDB_FILENAME

    @contextlib.contextmanager
    def upload_to_resultdb(self, build_dir: config_types.Path) -> Iterator[None]:
        """Context manager to wrap the test step. It will search for
        resultdb JSON files and upload them."""
        try:
            yield
        finally:
            with self.m.context(infra_steps=True):
                self._upload_to_resultdb(build_dir)

    def _upload_to_resultdb(self, build_dir: config_types.Path) -> None:
        if not self.m.resultdb.enabled:
            return  # pragma: no cover
        results_paths = self.m.file.glob_paths(
            "collect results.json",
            build_dir,
            f"**/{self.resultdb_filename}",
            test_data=[
                str(build_dir.joinpath(self.resultdb_filename)),
                str(build_dir.joinpath("test", self.resultdb_filename)),
            ],
        )
        if not results_paths:
            return  # pragma: no cover
        resultdb_base_variant = {
            "bucket": self.m.buildbucket.build.builder.bucket,
            "builder": self.m.buildbucket.build.builder.builder,
        }
        cmd = ["python3", self.resource("resultdb.py")]
        cmd.extend(f"--json={p}" for p in results_paths)
        try:
            step_result = self.m.step(
                "resultdb",
                self.m.resultdb.wrap(
                    cmd,
                    base_variant=resultdb_base_variant.copy(),
                    coerce_negative_duration=True,
                ),
            )
        except recipe_api.StepFailure as f:
            step_result = f.result
            assert step_result is not None
            step_result.presentation.status = self.m.step.WARNING
        if self.m.resultdb.current_invocation:
            inv_id = self.m.resultdb.current_invocation.removeprefix("invocations/")
            step_result.presentation.links["invocation"] = (
                f"https://luci-milo.appspot.com/ui/inv/{inv_id}"
            )
