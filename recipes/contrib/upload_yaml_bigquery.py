# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""
Recipe to upload a YAML file to a bigquery table.

Table should have this schema:
  field     type      Comment
  timestamp TIMESTAMP Commit timestamp
  revision  STRING    Commit hash
  data      STRING    Parsed data
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.upload_yaml_bigquery import InputProperties

from RECIPE_MODULES.fuchsia import (
    bqupload as bqupload_module,
    buildbucket_util as buildbucket_util_module,
    git as git_module,
    git_checkout as git_checkout_module,
    raw_result as raw_result_module,
    yaml as yaml_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    json as json_module,
    properties as properties_module,
    raw_io as raw_io_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    bqupload: bqupload_module.API
    context: context_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    json: json_module.API
    raw_io: raw_io_module.API
    raw_result: raw_result_module.API
    yaml: yaml_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    git_path, revision = api.git_checkout(props.repo)
    with api.context(cwd=git_path):
        timestamp = api.git(
            "commit timetsamp",
            "log",
            revision,
            "-1",
            "--format=%cI",
            stdout=api.raw_io.output_text(),
        ).stdout.rstrip()
        data_dict = api.yaml.read_file(
            "read " + props.yaml_path, props.yaml_path, test_data={"foo": "bar"}
        )
    data_str = api.json.dumps(data_dict, indent=2)
    rows = [{"timestamp": timestamp, "revision": revision, "data": data_str}]
    api.bqupload.insert(
        "upload to bigquery",
        project=props.bq_project,
        dataset=props.bq_dataset,
        table=props.bq_table,
        rows=rows,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    repo = "https://fuchsia.googlesource.com/infra/salt"
    yaml_path = "pillar/generated/crimson.sls"
    bq_project = "fuchsia-infra-monitoring-dev"
    bq_dataset = "salt_master_monitoring"
    bq_table = "crimson"
    yield (
        api.buildbucket_util.test("success", git_repo=repo)
        + api.properties(
            InputProperties(
                repo=repo,
                yaml_path=yaml_path,
                bq_project=bq_project,
                bq_dataset=bq_dataset,
                bq_table=bq_table,
            )
        )
    )
