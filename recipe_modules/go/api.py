# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import functools
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api, step_data

if TYPE_CHECKING:
    from . import DEPS


class GoApi(recipe_api.RecipeApi):
    """GoApi provides support for Go."""

    m: DEPS

    def build(
        self,
        args: Sequence[str | config_types.Path],
        step_name: str = "go build",
    ) -> step_data.StepData:
        cmd = [
            "build",
            *args,
        ]
        return self._run(step_name, cmd)

    def test(
        self,
        args: Sequence[str | config_types.Path],
        step_name: str = "go test",
        **kwargs: Any,
    ) -> step_data.StepData:
        cmd = [
            "test",
            *args,
        ]
        return self._run(step_name, cmd, **kwargs)

    def list(
        self,
        args: Sequence[str | config_types.Path],
        step_name: str = "go list",
        **kwargs: Any,
    ) -> step_data.StepData:
        cmd = [
            "list",
            *args,
        ]
        return self._run(step_name, cmd, **kwargs)

    def install(
        self,
        args: Sequence[str | config_types.Path],
        step_name: str = "go install",
    ) -> step_data.StepData:
        cmd = [
            "install",
            *args,
        ]
        return self._run(step_name, cmd)

    def _run(
        self,
        step_name: str,
        args: Sequence[str | config_types.Path],
        **kwargs: Any,
    ) -> step_data.StepData:
        env = {
            "GOROOT": str(self.go_root),
            # Clang is needed for cgo.
            "CC": str(self._clang),
            # Force Go to use the installed version instead of trying to
            # download its own version.
            "GOTOOLCHAIN": "local",
        }
        with self.m.linux_sdk():
            if self.m.context.env.get("GOOS", self.m.platform.name) == "linux":
                # The context API interprets bare percent signs as formatting
                # directives so they must be escaped.
                sysroot_dir = str(self.m.linux_sdk.sysroot).replace("%", "%%")
                env["CGO_CFLAGS"] = env["CGO_LDFLAGS"] = f"--sysroot={sysroot_dir}"
            with self.m.context(env=env, env_prefixes={"PATH": [self.go_bin]}):
                return self.m.step(
                    step_name,
                    [self.go_bin / "go", *args],
                    **kwargs,
                )

    @property
    def go_bin(self) -> config_types.Path:
        return self.go_root / "bin"

    @functools.cached_property
    def go_root(self) -> config_types.Path:
        with self.m.step.nest("ensure go"), self.m.context(infra_steps=True):
            # Force-install the linux sysroot and clang so the installation
            # steps don't pollute the top level.
            with self.m.linux_sdk():
                pass
            self._clang  # noqa: B018

            return self.m.cipd_ensure(
                self.resource("go/cipd.ensure"),
                "infra/3pp/tools/go/${platform}",
                executable_path="",
            )

    @functools.cached_property
    def _clang(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("clang/cipd.ensure"),
            "fuchsia/third_party/clang/${platform}",
            executable_path="bin/clang",
        )
