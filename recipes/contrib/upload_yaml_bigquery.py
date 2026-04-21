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

from PB.recipes.fuchsia.contrib.upload_yaml_bigquery import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/bqupload",
    "fuchsia/buildbucket_util",
    "fuchsia/git",
    "fuchsia/git_checkout",
    "fuchsia/raw_result",
    "fuchsia/yaml",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api, props):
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

        yaml_path = git_path / props.yaml_path
        if api.properties.get("test_mock_dir", False):
            api.path.mock_add_directory(yaml_path)

        if api.path.isdir(yaml_path):
            with api.step.nest(f"merge yaml directory {props.yaml_path}") as merge_step:
                files = api.file.listdir(
                    "list yaml files",
                    yaml_path,
                    test_data=["file1.yaml", "file2.yaml"],
                )
                data_dict = {}
                for f in sorted(files):
                    basename = api.path.basename(f)
                    file_data = api.yaml.read_file(
                        f"read {basename}",
                        f,
                        test_data={"a": {basename.partition(".")[0]: 1}},
                    )
                    data_dict = deep_merge(data_dict, file_data)
                merge_step.logs["merged_data.json"] = api.json.dumps(
                    data_dict, indent=2
                ).splitlines()
        else:
            data_dict = api.yaml.read_file(
                "read " + props.yaml_path, yaml_path, test_data={"foo": "bar"}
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


def deep_merge(dict1, dict2):
    for k, v in dict2.items():
        if isinstance(v, dict) and k in dict1 and isinstance(dict1[k], dict):
            dict1[k] = deep_merge(dict1[k], v)
        else:
            dict1[k] = v
    return dict1


def GenTests(api):
    repo = "https://fuchsia.googlesource.com/infra/salt"
    bq_project = "fuchsia-infra-monitoring-dev"
    bq_dataset = "salt_master_monitoring"
    bq_table = "crimson"
    yield (
        api.buildbucket_util.test("success", git_repo=repo)
        + api.properties(
            repo=repo,
            yaml_path="pillar/generated/crimson.sls",
            bq_project=bq_project,
            bq_dataset=bq_dataset,
            bq_table=bq_table,
        )
    )
    yield (
        api.buildbucket_util.test("success_dir", git_repo=repo)
        + api.properties(
            repo=repo,
            yaml_path="pillar/generated/crimson",
            bq_project=bq_project,
            bq_dataset=bq_dataset,
            bq_table=bq_table,
            test_mock_dir=True,
        )
    )
