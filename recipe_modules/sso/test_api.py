# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Test API for sso."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from recipe_engine import recipe_test_api


class SsoTestApi(recipe_test_api.RecipeTestApi):
    """Test API for sso."""

    def properties(self, hosts: Sequence[str] | None = None) -> dict[str, Any]:
        if hosts is None:
            hosts = ["fuchsia"]
        return {
            "$fuchsia/sso": {"hosts_to_configure_insteadof": list(hosts)},
        }
