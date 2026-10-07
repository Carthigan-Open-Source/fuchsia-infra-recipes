# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from recipe_engine import recipe_test_api, step_data

from PB.recipe_modules.fuchsia.cipd_acl_audit.options import Options

from RECIPE_MODULES.fuchsia.cipd_acl_audit.api import AUDIT_STEP_NAME, SCAN_STEP_NAME


class CipdAclAuditTestApi(recipe_test_api.RecipeTestApi):
    """Test helpers for building an Options message and mocking the scan."""

    def exception(
        self,
        rule: int,
        package_path: str,
        principal: str,
        reason: str = "test exception",
    ) -> Options.Exception:
        """Builds one accepted-finding entry."""
        return Options.Exception(
            rule=rule,
            package_path=package_path,
            principal=principal,
            reason=reason,
        )

    def options(
        self,
        prefixes: Mapping[str, bool],
        exceptions: Sequence[Options.Exception] = (),
        owner_groups: Sequence[str] = (),
        public_principals: Sequence[str] = (),
        **fields: Any,
    ) -> Options:
        """Builds an Options message; `prefixes` maps prefix name to private."""
        return Options(
            prefixes=[
                Options.Prefix(name=name, private=private)
                for name, private in prefixes.items()
            ],
            exceptions=list(exceptions),
            owner_groups=list(owner_groups),
            public_principals=list(public_principals),
            **fields,
        )

    def grant(
        self,
        package_path: str,
        role: str,
        principal: str,
        modified_by: str = "user:admin@google.com",
    ) -> dict[str, str]:
        """Builds one ACL grant, as scan_acls.py would report it."""
        return {
            "package_path": package_path,
            "role": role,
            "principal": principal,
            "modified_by": modified_by,
        }

    def prefix_result(
        self,
        grants: Sequence[dict] = (),
        package_count: int | None = None,
        errors: Sequence[str] = (),
    ) -> dict:
        """Builds the scan result for a single prefix.

        package_count defaults to non-zero, since a prefix listing zero
        packages is itself a violation; pass 0 explicitly to exercise that.
        """
        if package_count is None:
            package_count = max(len(grants), 1)
        return {
            "package_count": package_count,
            "scanned_count": package_count + 1,
            "grants": list(grants),
            "errors": list(errors),
        }

    def scan(
        self,
        prefixes: Mapping[str, Sequence[dict] | dict],
        step_name: str = AUDIT_STEP_NAME,
    ) -> step_data.StepData:
        """Mocks the scan step of an audit.

        Each prefix maps to a prefix_result(), or to a plain sequence of grants
        as a shorthand for the common case.
        """
        results = {
            prefix: value if isinstance(value, Mapping) else self.prefix_result(value)
            for prefix, value in prefixes.items()
        }
        return self.step_data(
            f"{step_name}.{SCAN_STEP_NAME}",
            self.m.json.output({"prefixes": results}),
        )
