# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import collections
from collections.abc import Sequence
from typing import TYPE_CHECKING

from recipe_engine import config_types, recipe_api

if TYPE_CHECKING:
    from . import DEPS

# 5 minutes should be long enough for symbol downloading & symbolizing.
SYMBOLIZER_TIMEOUT_SECS = 5 * 60


class SymbolizeApi(recipe_api.RecipeApi):
    """Symbolizes logs."""

    m: DEPS

    def in_place(
        self,
        symbolizer_tool: config_types.Path | str,
        paths: Sequence[config_types.Path],
        name: str = "symbolize logs",
        build_id_dirs: Sequence[config_types.Path | str] = (),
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
        try:
            self.m.python3(
                name,
                cmd,
                infra_step=True,
                timeout=timeout,
                # The symbolizer is single-threaded and CPU-bound, and loading
                # debug info for large binaries can take a couple of GiB, so
                # the default cost would let too many run at once on small
                # orchestrator VMs.
                cost=self.m.step.ResourceCost(cpu=1000, memory=2048),
            )
        except self.m.step.StepFailure as e:
            if not e.had_timeout:
                raise

    def _make_symbolizer_cmd(
        self,
        symbolizer_tool: config_types.Path | str,
        build_id_dirs: Sequence[config_types.Path | str] = (),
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
