# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import Any

from recipe_engine import recipe_test_api

from RECIPE_MODULES.fuchsia.buildbucket_util.api import BuildbucketUtilApi


class BuildbucketUtilTestApi(recipe_test_api.RecipeTestApi):
    # Exposed for use in examples
    MAX_SUMMARY_SIZE = BuildbucketUtilApi.MAX_SUMMARY_SIZE

    def test(  # pyrefly: ignore[bad-override]
        self,
        name: str,
        *args: Any,
        tryjob: bool = False,
        generic: bool = False,
        status: str = "SUCCESS",
        repo: str = "fuchsia",
        **kwargs: Any,
    ) -> recipe_test_api.TestData:
        """Returns a test case appropriate for yielding from GenTests().

        Overrides the default mock build input provided by the recipe engine
        with Fuchsia-specific data, which is more realistic for most recipes in
        the fuchsia recipes repo.

        Args:
            name (str): Test name.
            tryjob (bool): Whether the mocked Buildbucket input should contain
                gerrit_changes.
            status (str): Passed through to `api.test()`.
            repo (str): Name of the git repo URL to set in the BuildBucket
                input.
        """
        if tryjob and generic:
            raise ValueError(
                "can't set tryjob=True and generic=True"
            )  # pragma: no cover

        if not generic:
            kwargs.setdefault("git_repo", "https://fuchsia.googlesource.com/" + repo)
            kwargs.setdefault("on_backend", True)
        kwargs.setdefault("execution_timeout", 10 * 60 * 60)
        # "project" here refers to LUCI project, not git/jiri project.
        kwargs.setdefault("project", "fuchsia")

        if tryjob:
            build = self.m.buildbucket.try_build(**kwargs)
        elif generic:
            build = self.m.buildbucket.generic_build(**kwargs)
        else:
            build = self.m.buildbucket.ci_build(**kwargs)

        return super().test(name, *args, status=status, **kwargs) + build

    def tryjob_branch(self, branch: str) -> recipe_test_api.TestData:
        """Mocks the branch name returned by `triggering_branch`.

        Only valid for tests that mimic tryjobs, since the mocked step does not
        run in CI.
        """
        return self.step_data(
            "resolve triggering ref.get change details",
            self.m.json.output({"branch": branch}),
        )
