# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from recipe_engine import recipe_test_api, step_data


class DiskUtilTestApi(recipe_test_api.RecipeTestApi):
    """Test API for the disk_util recipe module."""

    DEFAULT_BUILD_SIZE_GB: float = 140.0
    DEFAULT_USED_GB: float = 200.0
    DEFAULT_TOTAL_GB: float = 2000.0

    def default_usage(
        self,
        path: str = "/some/path",
        architecture: str = "shared_cache",
        exists: bool = True,
        build_size_gb: float | None = DEFAULT_BUILD_SIZE_GB,
        build_size_bytes: int | None = None,
        used_gb: float | None = DEFAULT_USED_GB,
        total_gb: float | None = DEFAULT_TOTAL_GB,
        free_gb: float | None = None,
        utilization_percent: float | None = None,
    ) -> dict:
        """Construct structured disk usage dictionary for testing."""
        if not exists:
            return {
                "path": path,
                "cache_architecture": architecture,
                "exists": False,
                "build_size_bytes": None,
                "build_size_gb": None,
                "filesystem": None,
            }

        fs = None
        if used_gb is not None or total_gb is not None:
            if utilization_percent is not None:
                util_pct = utilization_percent
            elif total_gb:
                util_pct = round(((used_gb or 0.0) / total_gb * 100.0), 2)
            else:
                util_pct = 0.0

            if free_gb is None and total_gb is not None:
                calc_free = max(0.0, total_gb - (used_gb or 0.0))
            else:
                calc_free = free_gb or 0.0

            fs = {
                "total_bytes": int((total_gb or 0.0) * (1024**3)),
                "used_bytes": int((used_gb or 0.0) * (1024**3)),
                "free_bytes": int(calc_free * (1024**3)),
                "total_gb": total_gb or 0.0,
                "used_gb": used_gb or 0.0,
                "free_gb": calc_free,
                "utilization_percent": util_pct,
            }

        if build_size_bytes is None and build_size_gb is not None:
            calc_bytes = int(build_size_gb * (1024**3))
        else:
            calc_bytes = build_size_bytes if build_size_gb is not None else None

        return {
            "path": path,
            "cache_architecture": architecture,
            "exists": True,
            "build_size_bytes": calc_bytes,
            "build_size_gb": build_size_gb,
            "filesystem": fs,
        }

    def default_step_test_data(
        self,
        path: str = "/some/path",
        architecture: str = "unknown",
    ) -> recipe_test_api.StepTestData:
        """Step test data stream for default usage."""
        return self.m.raw_io.stream_output_text(
            self.m.json.dumps(self.default_usage(path=path, architecture=architecture))
        )

    def mock_usage(
        self,
        step_name: str,
        path: str = "/some/path",
        architecture: str = "shared_cache",
        exists: bool = True,
        build_size_gb: float | None = DEFAULT_BUILD_SIZE_GB,
        build_size_bytes: int | None = None,
        used_gb: float | None = DEFAULT_USED_GB,
        total_gb: float | None = DEFAULT_TOTAL_GB,
        free_gb: float | None = None,
        utilization_percent: float | None = None,
        retcode: int = 0,
    ) -> step_data.StepData:
        """Helper to mock disk_util.record_usage step output."""
        result = self.default_usage(
            path=path,
            architecture=architecture,
            exists=exists,
            build_size_gb=build_size_gb,
            build_size_bytes=build_size_bytes,
            used_gb=used_gb,
            total_gb=total_gb,
            free_gb=free_gb,
            utilization_percent=utilization_percent,
        )
        return self.step_data(
            step_name,
            stdout=self.m.raw_io.output_text(self.m.json.dumps(result)),
            retcode=retcode,
        )
