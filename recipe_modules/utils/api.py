# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Helper functions for common boilerplate tasks.

Top-level functions stored in __init__.py can be imported and used directly
(without needing a `RecipeApi` object) using `RECIPE_MODULES` imports. E.g.:

  from RECIPE_MODULES.fuchsia.utils import pluralize
"""

from __future__ import annotations

import traceback
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from recipe_engine import recipe_api

if TYPE_CHECKING:
    from . import DEPS


class UtilsApi(recipe_api.RecipeApi):
    m: DEPS

    def retry(
        self,
        func: Callable[..., Any],
        max_attempts: int,
        *,
        sleep: int | float = 5.0,
        backoff_factor: int | float = 1.5,
        args: Sequence[Any] = (),
        kwargs: Mapping[str, Any] | None = None,
    ) -> Any:
        """Retry the given function with exponential backoff.

        Args:
            func (callable): A function that performs the action that should
                be retried on failure. If it raises a `StepFailure` it will
                be retried. Any other exception will end the retry loop and
                bubble up.
            max_attempts (int): How many times to try before giving up.
            sleep (int or float): The time to sleep after the first attempt.
            backoff_factor (int or float): The factor by which the sleep time
                will be multiplied after each attempt.
            args: Positional arguments for func().
            kwargs: Keyword arguments for func().
        """
        for attempt in range(max_attempts):
            try:
                return func(*args, **(kwargs or {}))
            except self.m.step.StepFailure as ex:
                # We shouldn't retry if the step was cancelled because the build
                # is likely being shut down.
                #
                # As of 2021-12-22 there's no way to simulate step cancellation
                # in tests, so disable coverage.
                if ex.was_cancelled:  # pragma: no cover
                    raise
                if attempt == max_attempts - 1:
                    raise

            self.m.time.sleep(sleep)
            sleep *= backoff_factor

    def traceback_format_exc(self) -> str:
        """Simplify expectation file representation of exceptions.

        If in recipe unit testing, reduce the output of the exception to just
        the first line, cutting off the stack trace. This means expectation
        files don't change just because an unrelated line was added at another
        point in a source file. This is a no-op in production.

        Must be called from within an "except:" block.
        """

        text = traceback.format_exc()
        if self._test_data.enabled:
            # Prune the traceback so that the checked-in test expectations
            # don't contain source code line numbers, which often change.
            lines = text.splitlines()
            text = f"{lines[0]}\n... <traceback text omitted to simplify test expectations>\n{lines[-1]}"
        return text
