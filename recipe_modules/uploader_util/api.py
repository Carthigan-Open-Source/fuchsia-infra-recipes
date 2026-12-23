# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING

from recipe_engine import recipe_api

if TYPE_CHECKING:
    from . import DEPS, TEST_API


class UploaderUtilApi(recipe_api.RecipeApi):
    """Utilities for orchestrating CIPD uploader recipes."""

    m: DEPS
    test_api: TEST_API

    def get_published_git_revisions(
        self,
        pkg_name: str,
        ref: str = "latest",
    ) -> list[str]:
        """Returns git_revisions (or [git_revision]) from the published CIPD ref."""
        try:
            desc = self.m.cipd.describe(
                pkg_name,
                ref,
                test_data_tags=["git_revision:" + "a" * 40],
            )
        except self.m.step.StepFailure:
            return []
        # Multi-source packages attach both `git_revisions:<c0,c1,...>` and
        # `git_revision:<c0>`; single-source packages only attach `git_revision`.
        fallback_rev: str | None = None
        for tag in desc.tags:
            if tag.tag.startswith("git_revisions:"):
                return tag.tag.removeprefix("git_revisions:").split(",")
            if tag.tag.startswith("git_revision:"):
                fallback_rev = tag.tag.removeprefix("git_revision:")
        return [fallback_rev] if fallback_rev else []

    def get_published_git_revision(
        self,
        pkg_name: str,
        ref: str = "latest",
    ) -> str | None:
        """Returns the git_revision tag of the currently published CIPD ref, or None."""
        revs = self.get_published_git_revisions(pkg_name, ref=ref)
        return revs[0] if revs else None
