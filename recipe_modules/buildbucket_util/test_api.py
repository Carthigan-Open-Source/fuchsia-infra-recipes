# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_test_api
from RECIPE_MODULES.fuchsia.buildbucket_util.api import BuildbucketUtilApi


class BuildbucketUtilTestApi(recipe_test_api.RecipeTestApi):
    # Exposed for use in examples
    MAX_SUMMARY_SIZE = BuildbucketUtilApi.MAX_SUMMARY_SIZE

    def test(
        self,
        name,
        tryjob=False,
        status="success",
        git_repo="https://fuchsia.googlesource.com/fuchsia",
    ):
        """Returns a test case appropriate for yielding from GenTests().

        Overrides the default mock build input provided by the recipe engine
        with Fuchsia-specific data, which is more realistic for most recipes in
        the fuchsia recipes repo.

        Args:
            name (str): Test name.
            tryjob (bool): Whether the mocked Buildbucket input should contain
                gerrit_changes.
            status (str): Passed through to `api.status_check.test()`.
            git_repo (str): Repo URL to set in the BuildBucket input.
        """
        ret = self.m.status_check.test(name, status=status)

        if tryjob:
            ret += self.m.buildbucket.try_build(project="fuchsia", git_repo=git_repo)
        else:
            ret += self.m.buildbucket.ci_build(project="fuchsia", git_repo=git_repo)

        return ret
