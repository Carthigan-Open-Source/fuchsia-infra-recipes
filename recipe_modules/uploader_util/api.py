# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from recipe_engine import config_types, recipe_api

if TYPE_CHECKING:
    from . import DEPS, TEST_API


class UploaderRevisionResult(NamedTuple):
    should_build: bool
    commit: str | None


class UploaderUtilApi(recipe_api.RecipeApi):
    """Utilities for orchestrating CIPD uploader recipes."""

    m: DEPS
    test_api: TEST_API

    def prepare_checkout(
        self,
        pkg_name: str,
        checkout_dir: config_types.Path,
        current_revision: str,
        ref: str = "HEAD",
        search_tag_suffix: str = "",
        min_baking_delay_days: int = 0,
        force_build: bool = False,
        upload_package: bool = True,
        step_name: str = "prepare uploader checkout",
    ) -> UploaderRevisionResult:
        """Resolves the uploader commit, checks it out, and checks if a rebuild is needed.

        When min_baking_delay_days <= 0, immediately returns should_build=True
        with commit=current_revision without any git checkout or CIPD check.

        When min_baking_delay_days > 0, resolves the newest baked commit on ref
        and checks it out inside checkout_dir. If the repository is young or
        has no commit old enough, returns should_build=False with commit=None.
        Otherwise, checks if the CIPD package is already up-to-date and returns
        should_build=False if no rebuild is needed.

        Args:
            pkg_name: The target CIPD package name to check.
            checkout_dir: Path to the local git repository checkout.
            current_revision: The currently checked-out 40-character revision SHA.
            ref: Upstream branch or ref to search for mature commits.
            search_tag_suffix: Optional suffix string appended to git_revision tag.
            min_baking_delay_days: Minimum age in days required for the commit.
            force_build: Bypasses the up-to-date check and forces a build.
            upload_package: Whether the package will be uploaded to CIPD. If False, we do not check CIPD.
            step_name: Name of the step nest.

        Returns:
            An UploaderRevisionResult(should_build, commit).
        """
        if min_baking_delay_days <= 0:
            return UploaderRevisionResult(should_build=True, commit=current_revision)

        with self.m.step.nest(step_name), self.m.context(cwd=checkout_dir):
            commit = self.m.git.get_baked_commit(
                ref=ref,
                min_baking_delay_days=min_baking_delay_days,
            )
            if not commit:
                self.m.step.empty(
                    "no baked commit found; waiting for repository to mature"
                )
                return UploaderRevisionResult(should_build=False, commit=None)

            self.m.git("checkout baked commit", "checkout", commit)

            # Only query CIPD on scheduled CI runs that will upload. On CQ
            # tryjobs and led runs (where is_dev_or_try is True), always compile
            # from source by default so engineers testing recipe or build
            # modifications do not get false-green up-to-date short-circuits.
            should_check_cipd = (
                upload_package
                and not self.m.buildbucket_util.is_dev_or_try
                and not force_build
            )

            if should_check_cipd:
                tag_revision = commit + search_tag_suffix
                if self.m.cipd_util.is_package_up_to_date(
                    pkg_name, {"git_revision": tag_revision}
                ):
                    return UploaderRevisionResult(should_build=False, commit=commit)

            return UploaderRevisionResult(should_build=True, commit=commit)
