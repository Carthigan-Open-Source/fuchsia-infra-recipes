# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import collections
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api

if TYPE_CHECKING:
    from . import DEPS

# 5 minutes should be long enough for symbol downloading & symbolizing.
SYMBOLIZER_TIMEOUT_SECS = 5 * 60


class SymbolizeApi(recipe_api.RecipeApi):
    """Symbolizes logs."""

    m: DEPS

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._lock: recipe_api.futures.BoundedSemaphore | None = None

    def initialize(self) -> None:
        self._lock = self.m.futures.make_bounded_semaphore()

    def in_place(
        self,
        symbolizer_tool: config_types.Path,
        paths: Sequence[config_types.Path],
        name: str = "symbolize logs",
        build_id_dirs: Sequence[config_types.Path] = (),
        debug_symbol_url: str | None = None,
    ) -> None:
        """Symbolizes multiple log files on disk in a single step.

        Overwrites each file in `paths` in-place with its symbolized output.
        """
        if not paths:
            return
        # Remove duplicates.
        paths = list(collections.OrderedDict.fromkeys(paths))
        symbolizer_cmd = self._make_symbolizer_cmd(
            symbolizer_tool, build_id_dirs, debug_symbol_url
        )

        payload = {
            "cmd": [str(c) for c in symbolizer_cmd],
            "paths": [str(p) for p in paths],
        }
        cmd = [
            self.resource("batch_symbolize.py"),
            "--input",
            self.m.json.input(payload),
        ]
        timeout = SYMBOLIZER_TIMEOUT_SECS + 5 * len(paths)
        # zxdb writes downloaded symbols to `<cache_dir>/<build_id>.debug.part`
        # before renaming, so concurrent symbolizer processes sharing
        # `--symbol-cache` can race. Serialize symbolization at the recipe level
        # so waiting greenlets do not burn their step timeout in the queue.
        assert self._lock
        with self._lock:
            try:
                self.m.python3(name, cmd, infra_step=True, timeout=timeout)
            except self.m.step.StepFailure as e:
                if not e.had_timeout:
                    raise

    def _make_symbolizer_cmd(
        self,
        symbolizer_tool: config_types.Path,
        build_id_dirs: Sequence[config_types.Path] = (),
        debug_symbol_url: str | None = None,
    ) -> list[config_types.Path | str]:
        assert build_id_dirs or debug_symbol_url, (
            "one of a build-id directory or debug_symbol_url must be supplied"
        )
        cmd: list[config_types.Path | str] = [symbolizer_tool]
        for build_id_dir in build_id_dirs:
            cmd.extend(["--build-id-dir", build_id_dir])
        if debug_symbol_url:
            # The symbolize tool accepts a "symbol-server" argument which
            # in reality is a GCS URL hosting debug symbols indexed by build ID.
            cmd.extend(
                [
                    "--symbol-server",
                    debug_symbol_url,
                    "--symbol-cache",
                    self.m.path.cache_dir / "symbol",
                ]
            )
        return cmd
