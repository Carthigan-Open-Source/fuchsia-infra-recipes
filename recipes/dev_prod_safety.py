# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for running Dev vs Prod Safety Gating checks."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.dev_prod_safety import InputProperties

from RECIPE_MODULES.fuchsia import (
    bigquery as bigquery_module,
    bqupload as bqupload_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    file as file_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    bigquery: bigquery_module.API
    bqupload: bqupload_module.API
    file: file_module.API
    json: json_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    file: file_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    # 1. Run unit tests to verify statistical engine.
    runner_test_py = api.resource("dev_prod_safety_runner_test.py")
    runner_spec = api.resource("dev_prod_safety_runner.vpython3")

    api.step(
        "Run Dev-vs-Prod unit tests",
        [
            "vpython3",
            "-vpython-spec",
            runner_spec,
            runner_test_py,
            "-v",
        ],
    )

    # A run that is meant to upload must not skip the upload silently because
    # a destination property is missing. Check before the query runs.
    if not props.dry_run:
        assert (
            props.dest_bigquery_project
            and props.dest_bigquery_dataset
            and props.dest_bigquery_table
        ), "dest_bigquery_* must all be set when dry_run is false"

    alpha = props.alpha or 0.05

    # The default is 3 days (72 hours). On live CI data a typical row needs a
    # Dev failure rate of about 62% to reach significance over 24 hours, 22%
    # over 72 hours, and 9% over seven days. A longer window is more
    # sensitive, but it also keeps a fixed regression in the window, and the
    # builder red, for longer. Three days still reaches back to Friday when
    # the builder runs on a Monday.
    lookback_hours = props.lookback_hours or 72

    # 2. Load the SQL query from resource directory.
    sql_path = api.resource("query_dev_vs_prod.sql")
    sql_query = api.file.read_text("Read Dev-vs-Prod SQL Query", sql_path)

    # The bigquery module has no query parameter support, so the window is
    # substituted here. Fail loudly if the placeholder is gone, rather than
    # run a query with the wrong window.
    placeholder = "@lookback_hours"
    assert placeholder in sql_query, f"{placeholder} missing from the SQL query"
    sql_query = sql_query.replace(placeholder, str(lookback_hours))

    # BigQuery query jobs must execute under fuchsia-infra where builder service
    # accounts have IAM job permissions.
    api.bigquery.project = "fuchsia-infra"

    # Allocate temporary paths.
    raw_data_path = api.path.mkstemp("bq_raw_data.json")
    results_out_path = api.path.mkstemp("anomalies_detected.json")

    # 3. Fetch Dev-vs-Prod data from BigQuery.
    api.bigquery.query("Query Dev-vs-Prod telemetry", sql_query, raw_data_path)

    # 4. Run the Fisher exact safety check using vpython3.
    runner_py = api.resource("dev_prod_safety_runner.py")

    api.step(
        "Run Dev-vs-Prod safety checks",
        [
            "vpython3",
            "-vpython-spec",
            runner_spec,
            runner_py,
            "--input-json",
            raw_data_path,
            "--output-json",
            results_out_path,
            "--alpha",
            str(alpha),
        ],
    )

    # 5. Read output results and present summary.
    results = api.file.read_json("Read detected anomalies", results_out_path)
    anomalies = results["anomalies"]
    summary_html = results["summary_html"]

    summary_step = api.step.empty("Dev-vs-Prod Safety Summary")
    summary_step.presentation.properties["anomalies"] = anomalies
    summary_step.presentation.logs["anomalies.json"] = api.json.dumps(
        anomalies, indent=2
    )
    summary_step.presentation.step_text = summary_html

    # 6. Upload detected anomalies to the BigQuery destination table.
    if not props.dry_run and anomalies:
        api.bqupload.insert(
            "Upload safety anomalies to BigQuery",
            project=props.dest_bigquery_project,
            dataset=props.dest_bigquery_dataset,
            table=props.dest_bigquery_table,
            rows=anomalies,
        )

    # 7. Fail the builder if any regressions were detected.
    if anomalies:
        raise api.step.StepFailure(
            f"Dev-vs-Prod safety checks detected {len(anomalies)} regressions."
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    # The recipe asserts that this placeholder is present, so the mock query
    # must carry it.
    MOCK_SQL = "SELECT INTERVAL @lookback_hours HOUR;"

    # Shaped like the real query output: DETAIL rows and COVERAGE rows in one
    # result, told apart by row_kind.
    mock_bq_data = [
        {
            "row_kind": "DETAIL",
            "test_id": "test-A",
            "variant_hash": "variant-hash",
            "device_type": "Astro-arm64",
            "pass_prod": 1000,
            "fail_prod": 2,
            "pass_dev": 90,
            "fail_dev": 10,
            "latest_failed_dev_build_id": "8700000000000000001",
            "latest_passed_prod_build_id": "8700000000000000002",
        },
        {
            "row_kind": "COVERAGE",
            "device_type": "Astro-arm64",
            "prod_groups": 2220,
            "covered_groups": 2000,
            "prod_runs": 318799,
            "dev_runs": 100000,
            "latest_failed_dev_build_id": None,
            "latest_passed_prod_build_id": None,
        },
    ]

    # detected_timestamp is included because the runner always adds it, and
    # the destination table needs it. The recipe must not set it here.
    mock_anomalies = [
        {
            "test_id": "test-A",
            "variant_hash": "variant-hash",
            "device_type": "Astro-arm64",
            "observed_rate": 0.1,
            "peer_rate": 0.002,
            "p_value": 0.001,
            "q_value": 0.001,
            "latest_failed_dev_build_id": "8700000000000000001",
            "latest_passed_prod_build_id": "8700000000000000002",
            "detected_timestamp": "2026-09-18T00:00:00+00:00",
        }
    ]

    mock_results = {
        "anomalies": mock_anomalies,
        "summary_html": (
            "<h4>Dev vs Prod Statistically Significant Regressions (1)</h4>"
        ),
    }

    mock_clean_results = {
        "anomalies": [],
        "summary_html": (
            "No statistically significant Dev vs Prod regressions detected."
        ),
    }

    yield (
        api.test("basic_dry_run", status="FAILURE")
        + api.properties(InputProperties(dry_run=True))
        + api.step_data(
            "Read Dev-vs-Prod SQL Query",
            api.file.read_text(MOCK_SQL),
        )
        + api.step_data(
            "Query Dev-vs-Prod telemetry",
            stdout=api.raw_io.output_text(api.json.dumps(mock_bq_data)),
        )
        + api.step_data(
            "Read detected anomalies",
            api.file.read_json(mock_results),
        )
    )

    yield (
        api.test("upload_anomalies", status="FAILURE")
        + api.properties(
            InputProperties(
                dry_run=False,
                dest_bigquery_project="fuchsia-infra-monitoring-prod",
                dest_bigquery_dataset="failure_anomalies",
                dest_bigquery_table="dev_prod_anomalies",
                lookback_hours=48,
            )
        )
        + api.step_data(
            "Read Dev-vs-Prod SQL Query",
            api.file.read_text(MOCK_SQL),
        )
        + api.step_data(
            "Query Dev-vs-Prod telemetry",
            stdout=api.raw_io.output_text(api.json.dumps(mock_bq_data)),
        )
        + api.step_data(
            "Read detected anomalies",
            api.file.read_json(mock_results),
        )
    )

    yield (
        api.test("clean_pass")
        + api.properties(InputProperties(dry_run=True))
        + api.step_data(
            "Read Dev-vs-Prod SQL Query",
            api.file.read_text(MOCK_SQL),
        )
        + api.step_data(
            "Query Dev-vs-Prod telemetry",
            stdout=api.raw_io.output_text(api.json.dumps(mock_bq_data)),
        )
        + api.step_data(
            "Read detected anomalies",
            api.file.read_json(mock_clean_results),
        )
    )
