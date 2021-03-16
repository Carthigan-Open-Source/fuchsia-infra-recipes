# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_test_api
from RECIPE_MODULES.fuchsia.buildbucket_util.api import BuildbucketUtilApi


class BuildbucketUtilTestApi(recipe_test_api.RecipeTestApi):
    # Exposed for use in examples
    MAX_SUMMARY_SIZE = BuildbucketUtilApi.MAX_SUMMARY_SIZE
