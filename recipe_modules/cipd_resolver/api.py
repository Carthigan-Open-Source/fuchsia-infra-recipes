# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api, step_data

if TYPE_CHECKING:
    from . import DEPS


class CipdResolverApi(recipe_api.RecipeApi):
    """API for finding common tags from a list of CIPD packages."""

    m: DEPS

    DEFAULT_TIMEOUT = datetime.timedelta(minutes=10)

    def resolve_common_tags(
        self,
        ref: str,
        tag_name: str,
        packages: Iterable[str],
        packages_requiring_ref: Collection[str] = (),
        step_name: str = "resolve common tags",
    ) -> list[str]:
        """Resolve tags shared by a list of CIPD packages.

        This is useful when attempting to resolve a version to which a group of
        packages should be rolled, where the packages come from the same source
        repo and need to stay in sync to ensure mutual compatibility.
        """
        args = [
            "resolve",
            "-json-output",
            self.m.json.output(),
            "-verbose",
            "-ref",
            ref,
            "-tag",
            tag_name,
        ]

        flexible_packages = [p for p in packages if p not in packages_requiring_ref]
        for p in flexible_packages:
            args += ["-flexible-pkg", p]
        for p in packages_requiring_ref:
            args += ["-strict-pkg", p]

        # TODO(olivernewman): Bubble an error message up to the build's
        # summary_markdown.
        return self._run(step_name, args).json.output or []

    @property
    def _cipd_resolver_tool(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/infra/cipd-resolver/${platform}",
        )

    def _run(
        self, step_name: str, args: list[Any], **kwargs: Any
    ) -> step_data.StepData:
        kwargs.setdefault("timeout", self.DEFAULT_TIMEOUT)
        return self.m.step(step_name, [self._cipd_resolver_tool] + args, **kwargs)
