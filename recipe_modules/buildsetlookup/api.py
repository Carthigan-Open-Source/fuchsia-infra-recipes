# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING

from recipe_engine import config_types, recipe_api

if TYPE_CHECKING:
    from . import DEPS


class BuildSetLookupApi(recipe_api.RecipeApi):
    """APIs for retrieving the build ID for a given buildset and builder ID."""

    m: DEPS

    def __call__(
        self,
        step_name: str,
        builder: str,
        buildset: str,
        build_status: int | None = None,
        leak_to: config_types.Path | None = None,
        retries: int = 0,
        interval: int = 0,
    ) -> str:
        """Retrieves the build ID for a given buildset and builder ID.

        Args:
          step_name (str): The name of the step produced.
          builder (str): A fully-qualified buildbucket v2 builder ID,
            consisting of <project>/<project-namespaced bucket>/<builder name>. For example:
            'fuchsia/ci/core.x64-release'.
          buildset (str): A fully-qualified buildbucket V2 buildset tag,
            consisting of commit/gitiles/<host>/<repo>/+/<commit ID>.  For example:
            'commit/gitiles/fuchsia.googlesource.com/foo/+/e3127e0bd6d57da7a5959ee70eb0a396590e6d53'.
          build_status (int): The expected buildbucket status code of the build. If
            None, use tool's default (12, SUCCESS).
          leak_to (Path): If leak_to is provided, it must be a Path object. This path will be used in
            place of a random temporary file, and the file will not be deleted at the end of the step.
          retries (int): Number of times to retry lookup, in case builds are not yet
            triggered.
          interval (int): Interval between retries in seconds.
        """
        step_args: list[config_types.Path | str | int] = [
            self._buildsetlookup_client,
            "-builder-id",
            builder,
            "-build-set",
            buildset,
        ]
        if build_status is not None:
            step_args.extend(["-build-status", build_status])

        with self.m.step.nest(step_name):
            attempt = 0
            while True:
                step = self.m.step(
                    f"attempt {int(attempt)}",
                    step_args,
                    stdout=self.m.raw_io.output_text(leak_to=leak_to),
                    ok_ret=(0, 1),
                )
                if step.retcode:
                    if attempt < retries:
                        self.m.time.sleep(interval)
                        attempt += 1
                        continue
                    else:
                        step.presentation.status = self.m.step.EXCEPTION
                        wait_time = interval * (retries + 1)
                        raise self.m.step.InfraFailure(
                            f"after waiting {wait_time}s, could not find build for {builder}, buildset {buildset}",
                        )
                return step.stdout

    @property
    def _buildsetlookup_client(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/infra/buildsetlookup/${platform}",
        )
