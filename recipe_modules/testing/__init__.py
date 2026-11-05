# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from PB.recipe_modules.fuchsia.testing.properties import InputProperties

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    catapult as catapult_module,
    cipd_util as cipd_util_module,
    emu as emu_module,
    gsutil as gsutil_module,
    swarming_retry as swarming_retry_module,
    symbolize as symbolize_module,
    testing_requests as testing_requests_module,
    testsharder as testsharder_module,
    utils as utils_module,
)
from RECIPE_MODULES.recipe_engine import (
    archive as archive_module,
    buildbucket as buildbucket_module,
    cas as cas_module,
    context as context_module,
    file as file_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
    resultdb as resultdb_module,
    step as step_module,
    swarming as swarming_module,
    url as url_module,
)

from .api import TestingApi as API
from .test_api import FuchsiaTestTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    archive: archive_module.API
    build: build_module.API
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    cas: cas_module.API
    cas_util: cas_util_module.API
    catapult: catapult_module.API
    cipd_util: cipd_util_module.API
    context: context_module.API
    emu: emu_module.API
    file: file_module.API
    gsutil: gsutil_module.API
    json: json_module.API
    path: path_module.API
    properties: properties_module.API
    raw_io: raw_io_module.API
    resultdb: resultdb_module.API
    step: step_module.API
    swarming: swarming_module.API
    swarming_retry: swarming_retry_module.API
    symbolize: symbolize_module.API
    testing_requests: testing_requests_module.API
    testsharder: testsharder_module.API
    url: url_module.API
    utils: utils_module.API


PROPERTIES = InputProperties

__all__ = ["API", "DEPS", "PROPERTIES", "TEST_API"]
