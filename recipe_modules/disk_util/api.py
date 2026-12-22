# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from recipe_engine import recipe_api
from recipe_engine.config_types import Path

if TYPE_CHECKING:
    from . import DEPS, TEST_API


class DiskUtilApi(recipe_api.RecipeApi):
    """Module for querying and recording disk usage metrics across builds."""

    m: DEPS
    test_api: TEST_API

    def record_usage(
        self,
        step_name: str,
        path: Path | str | None,
        architecture: str = "unknown",
        timeout: int = 30,
    ) -> dict:
        """Query filesystem and build directory usage and record in output properties.

        Args:
            step_name: Name of the step to display in the UI.
            path: Target directory to measure.
            architecture: The cache architecture (e.g. 'shared_cache',
                'swarming_cache', 'clean_build').
            timeout: Timeout in seconds for directory size calculation (default
                30). Values below 30 are bumped to 30.

        Returns:
            A dict containing structured disk usage statistics.
        """
        if not path or (isinstance(path, str) and not path.strip()):
            return {}

        timeout = max(30, timeout)

        cmd = [
            "python3",
            "-u",
            self.resource("disk_usage.py"),
            "--path",
            path,
            "--architecture",
            architecture,
            "--timeout",
            str(timeout),
        ]

        try:
            step_result = self.m.step(
                step_name,
                cmd,
                ok_ret="any",
                stdout=self.m.raw_io.output_text(add_output_log=True),
                stderr=self.m.raw_io.output_text(add_output_log=True),
                step_test_data=lambda: cast(
                    "TEST_API", self.test_api
                ).default_step_test_data(
                    path=str(path),
                    architecture=architecture,
                ),
            )

            if step_result.retcode != 0:
                step_result.presentation.status = self.m.step.WARNING
                step_result.presentation.step_text = "Failed to query disk usage"
                return {}

            usage = None
            if step_result.stdout:
                try:
                    parsed = self.m.json.loads(step_result.stdout.strip())
                    if isinstance(parsed, dict):
                        usage = parsed
                except ValueError:
                    pass

            if not usage:
                step_result.presentation.status = self.m.step.WARNING
                step_result.presentation.step_text = "Failed to parse disk usage"
                return {}

            arch = usage.get("cache_architecture") or architecture or "unknown"
            step_result.presentation.properties["disk_cache_architecture"] = arch

            fs = usage.get("filesystem")
            if isinstance(fs, dict) and isinstance(fs.get("used_gb"), (int, float)):
                step_result.presentation.properties["disk_used_gb"] = fs["used_gb"]

            if isinstance(usage.get("build_size_gb"), (int, float)):
                step_result.presentation.properties["build_size_gb"] = usage[
                    "build_size_gb"
                ]

            arch_tag = f"[{arch}] "
            if not usage.get("exists", True):
                step_result.presentation.status = self.m.step.WARNING
                step_result.presentation.step_text = (
                    f"{arch_tag}Target path does not exist"
                )
            else:
                has_build_gb = isinstance(usage.get("build_size_gb"), (int, float))
                has_fs = isinstance(fs, dict) and (
                    isinstance(fs.get("used_gb"), (int, float))
                    or isinstance(fs.get("total_gb"), (int, float))
                )

                if has_fs and has_build_gb:
                    assert isinstance(fs, dict)
                    build_gb = usage["build_size_gb"]
                    used_gb = (
                        fs.get("used_gb")
                        if isinstance(fs.get("used_gb"), (int, float))
                        else 0.0
                    )
                    total_gb = (
                        fs.get("total_gb")
                        if isinstance(fs.get("total_gb"), (int, float))
                        else 0.0
                    )
                    util_pct = (
                        fs.get("utilization_percent")
                        if isinstance(fs.get("utilization_percent"), (int, float))
                        else 0.0
                    )
                    step_result.presentation.step_text = f"{arch_tag}Build: {build_gb:.1f} GB | FS: {used_gb:.1f} GB / {total_gb:.1f} GB ({util_pct:.1f}%)"
                elif has_fs:
                    assert isinstance(fs, dict)
                    used_gb = (
                        fs.get("used_gb")
                        if isinstance(fs.get("used_gb"), (int, float))
                        else 0.0
                    )
                    total_gb = (
                        fs.get("total_gb")
                        if isinstance(fs.get("total_gb"), (int, float))
                        else 0.0
                    )
                    util_pct = (
                        fs.get("utilization_percent")
                        if isinstance(fs.get("utilization_percent"), (int, float))
                        else 0.0
                    )
                    step_result.presentation.step_text = f"{arch_tag}FS: {used_gb:.1f} GB / {total_gb:.1f} GB ({util_pct:.1f}%)"
                elif has_build_gb:
                    build_gb = usage["build_size_gb"]
                    step_result.presentation.step_text = (
                        f"{arch_tag}Build: {build_gb:.1f} GB"
                    )
                else:
                    step_result.presentation.status = self.m.step.WARNING
                    step_result.presentation.step_text = (
                        f"{arch_tag}No disk metrics available"
                    )

            return usage
        except Exception:  # pragma: no cover
            return {}
