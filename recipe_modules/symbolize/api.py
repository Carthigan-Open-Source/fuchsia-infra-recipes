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

    OUTPUT_JSON = "symbolizer-output.json"

    def __call__(
        self,
        symbolizer_tool: config_types.Path,
        data: str,
        name: str = "symbolize logs",
        build_id_dirs: Sequence[config_types.Path] = (),
        debug_symbol_url: str | None = None,
        output_path: config_types.Path | None = None,
        json_output: config_types.Path | None = None,
    ) -> str:
        """Invokes zircon's symbolization script to symbolize the given data.

        Args:
          symbolizer_tool (Path): The path to the symbolizer tool.
          data (String): Step output.
          build_id_dirs (seq(Path)): A list of build-id directories.
          debug_symbol_url (str): A GCS URL hosting debug symbols.
          output_path (Path): The path to save the symbolizer stdout to.
          json_output (Path): The path to save the symbolizer json trigger
            information to.

        Returns:
          Symbolizer output, split into lines.
        """
        symbolizer_cmd = self._make_symbolizer_cmd(
            symbolizer_tool, build_id_dirs, debug_symbol_url
        )

        if json_output:
            # We intentionally avoid using a json output placeholder here because
            # doing so would require loading the entire (possibly massive) symbolizer
            # output json into memory, which can cause OOMs.
            symbolizer_cmd.extend(["--dumpfile-output", json_output])

        try:
            return self.m.step(
                name,
                symbolizer_cmd,
                stdin=self.m.raw_io.input(data=data),
                stdout=self.m.raw_io.output_text(leak_to=output_path),
                step_test_data=lambda: self.m.raw_io.test_api.stream_output_text(data),
                infra_step=True,
                timeout=SYMBOLIZER_TIMEOUT_SECS,
            ).stdout
        except self.m.step.StepFailure as e:
            step = self.m.step.active_result
            # Log stdin and stdout for easier debugging.
            step.presentation.logs["stdin"] = data.splitlines()
            # We could use the `add_output_log` arg to raw_io.output_text() to add
            # this log, but it results in a less concise log name, and isn't
            # supported for input placeholders, so stdout and stdin would be
            # logged in different ways.
            step.presentation.logs["stdout"] = step.stdout.splitlines()
            # If there are too many crashes in the input, the symbolizer might
            # take arbitrary long time to symbolize all crashes. Do not consider
            # it as a failure.
            if not e.had_timeout:
                raise
            return step.stdout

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
