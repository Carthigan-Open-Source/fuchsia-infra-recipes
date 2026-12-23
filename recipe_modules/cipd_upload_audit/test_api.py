# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from recipe_engine import recipe_test_api

from PB.recipe_modules.fuchsia.cipd_upload_audit.options import Options

from RECIPE_MODULES.fuchsia.cipd_upload_audit.api import (
    AUDIT_STEP_NAME,
    HUMAN,
    LEGACY,
    SCAN_STEP_NAME,
)

# The simulated time that tests start at, and one day in seconds.
NOW = 1337000000
DAY = 24 * 60 * 60
RECENT_TS = NOW - DAY


class CipdUploadAuditTestApi(recipe_test_api.RecipeTestApi):
    """Test helpers for building Options and mocking the scan and state."""

    def options(self, prefixes: Sequence[str]) -> Options:
        """Builds an Options message."""
        return Options(prefixes=list(prefixes))

    def upload(
        self,
        package: str,
        registered_by: str,
        instance_id: str = "instance-id",
        registered_ts: int = RECENT_TS,
    ) -> dict[str, Any]:
        """Builds one upload, as scan_uploads.py would report it."""
        kind = (
            LEGACY
            if registered_by.lower().endswith("@fuchsia-infra.iam.gserviceaccount.com")
            else HUMAN
        )
        return {
            "package": package,
            "instance_id": instance_id,
            "registered_by": registered_by,
            "registered_ts": registered_ts,
            "kind": kind,
        }

    def error(self, package: str, error: str = "timeout") -> dict[str, str]:
        """Builds one failed package query, as scan_uploads.py would report it."""
        return {"package": package, "error": error}

    def prefix_result(
        self,
        uploads: Sequence[dict] = (),
        package_count: int = 10,
        errors: Sequence[dict] = (),
        list_error: str = "",
    ) -> dict:
        """Builds the scan result for a single prefix."""
        return {
            "list_error": list_error,
            "package_count": package_count,
            "uploads": list(uploads),
            "errors": list(errors),
        }

    def scan(
        self, prefixes: Mapping[str, Sequence[dict] | dict]
    ) -> recipe_test_api.TestData:
        """Mocks the scan step of an audit.

        Each prefix maps to a prefix_result(), or to a plain sequence of uploads
        as a shorthand for the common case.
        """
        results = {
            prefix: value if isinstance(value, Mapping) else self.prefix_result(value)
            for prefix, value in prefixes.items()
        }
        return self.step_data(
            f"{AUDIT_STEP_NAME}.{SCAN_STEP_NAME}",
            self.m.json.output({"prefixes": results}),
        )

    def previous_state(
        self,
        human: Sequence[str] = (),
        legacy: Sequence[str] = (),
        prefix: str = "fuchsia",
    ) -> recipe_test_api.TestData:
        """Mocks the state saved by the previous run for `prefix`."""
        return self.m.builder_state(
            {prefix: {HUMAN: list(human), LEGACY: list(legacy)}},
            prefix=AUDIT_STEP_NAME,
        )
