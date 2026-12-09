# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    artifacts as artifacts_module,
    binary_size as binary_size_module,
    build_sandbox as build_sandbox_module,
    buildbucket_util as buildbucket_util_module,
    buildproxywrap as buildproxywrap_module,
    cache as cache_module,
    cas_util as cas_util_module,
    checkout as checkout_module,
    gerrit as gerrit_module,
    gsutil as gsutil_module,
    macos_sdk as macos_sdk_module,
    recipe_testing as recipe_testing_module,
    reported_step as reported_step_module,
    testsharder as testsharder_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cas as cas_module,
    context as context_module,
    file as file_module,
    futures as futures_module,
    json as json_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    proto as proto_module,
    step as step_module,
    swarming as swarming_module,
)

from .api import FuchsiaBuildApi as API
from .test_api import FuchsiaBuildTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    artifacts: artifacts_module.API
    binary_size: binary_size_module.API
    build_sandbox: build_sandbox_module.API
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    buildproxywrap: buildproxywrap_module.API
    cache: cache_module.API
    cas: cas_module.API
    cas_util: cas_util_module.API
    checkout: checkout_module.API
    context: context_module.API
    file: file_module.API
    futures: futures_module.API
    gerrit: gerrit_module.API
    gsutil: gsutil_module.API
    json: json_module.API
    macos_sdk: macos_sdk_module.API
    path: path_module.API
    platform: platform_module.API
    properties: properties_module.API
    proto: proto_module.API
    recipe_testing: recipe_testing_module.API
    reported_step: reported_step_module.API
    step: step_module.API
    swarming: swarming_module.API
    testsharder: testsharder_module.API


__all__ = ["API", "DEPS", "TEST_API"]
