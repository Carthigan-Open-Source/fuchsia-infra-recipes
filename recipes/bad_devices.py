# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for running Bad Devices Anomaly Detection."""

from __future__ import annotations

from PB.recipes.fuchsia.bad_devices import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/bigquery",
    "fuchsia/raw_result",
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
    # 1. Run unit tests to verify statistical engine
    runner_test_py = api.resource("bad_devices_runner_test.py")
    runner_spec = api.resource("bad_devices_runner.vpython3")

    api.step(
        "Run Bad Devices unit tests",
        [
            "vpython3",
            "-vpython-spec",
            runner_spec,
            runner_test_py,
            "-v",
        ],
    )

    lookback_days = props.lookback_days or 30
    alpha = props.alpha or 0.05

    # 2. Load the SQL query from resource directory
    sql_path = api.resource("query_bad_devices.sql")
    sql_template = api.file.read_text("Read Bad Devices SQL Query", sql_path)
    sql_query = sql_template.format(lookback_days=lookback_days)

    # BigQuery query jobs must execute under fuchsia-infra where builder service accounts have IAM job permissions.
    api.bigquery.project = "fuchsia-infra"

    # Allocate temporary paths
    raw_data_path = api.path.mkstemp("bq_raw_data.json")
    results_out_path = api.path.mkstemp("anomalies_detected.json")

    # 3. Fetch historical data from BigQuery
    api.bigquery.query("Query historical telemetry", sql_query, raw_data_path)

    # 4. Run the outlier detection algorithm using vpython3
    runner_py = api.resource("bad_devices_runner.py")
    runner_spec = api.resource("bad_devices_runner.vpython3")

    api.step(
        "Run Bad Devices outlier detection",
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

    # 5. Read output results and present summary
    results = api.file.read_json("Read detected anomalies", results_out_path)
    summary_step = api.step.empty("BOCD Results Summary")
    present_summary_step(api, summary_step, results)


def present_summary_step(api, summary_step, results):
    """Attach presentation summary HTML and raw JSON logs to summary_step."""
    anomalies = results["anomalies"]
    unique_bots = results["unique_bots"]
    summary_html = results["summary_html"]

    summary_step.presentation.properties["anomalies"] = anomalies
    summary_step.presentation.logs["anomalies.json"] = api.json.dumps(
        anomalies, indent=2
    )
    summary_step.presentation.logs["unique_bots_summary.json"] = api.json.dumps(
        unique_bots, indent=2
    )
    summary_step.presentation.step_text = summary_html


def GenTests(api):
    def properties(
        bigquery_project="fuchsia-infra",
        lookback_days=30,
        alpha=0.05,
    ):
        return api.properties(
            bigquery_project=bigquery_project,
            lookback_days=lookback_days,
            alpha=alpha,
        )

    # Mock BQ query data
    mock_bq_data = [
        {
            "bot_id": "bot-1",
            "test_id": "test-A",
            "variant_hash": "variant-hash",
            "builder": "builder-A",
            "test_environment": "env",
            "run_date": "2026-06-01",
            "passes": 10,
            "failures": 0,
            "total_tasks": 10,
        }
    ]

    # Mock output results
    mock_results = {
        "anomalies": [
            {
                "bot_id": "bot-2",
                "test_id": "test-A",
                "variant_hash": "variant-hash",
                "builder": "builder-A",
                "project": "turquoise",
                "observed_rate": 0.5,
                "peer_rate": 0.0,
                "q_value": 0.01,
                "statistical_residual": 3.5,
                "test_environment": "env",
                "stable_window_days": 10,
                "recent_status": "FAILING",
                "latest_failed_task_id": "task-123",
                "latest_failed_build_id": "build-456",
                "detected_timestamp": "2026-07-08T21:00:00Z",
            }
        ],
        "unique_bots": [
            {
                "bot_id": "bot-2",
                "test_environment": "env",
                "builder": "builder-A",
                "anomaly_count": 1,
                "max_residual": 3.5,
                "worst_fail_rate": 0.5,
                "peer_rate": 0.0,
                "worst_test": "test-A",
                "status": "FAILING",
            }
        ],
        "summary_html": "<h3>Table 1: Unique Bad Bots Summary</h3>",
    }

    mock_empty_results = {
        "anomalies": [],
        "unique_bots": [],
        "summary_html": "No persistent bot outliers detected.",
    }

    yield (
        api.test("basic")
        + properties()
        + api.step_data(
            "Read Bad Devices SQL Query",
            api.file.read_text("SELECT 1;"),
        )
        + api.step_data(
            "Query historical telemetry",
            stdout=api.raw_io.output_text(api.json.dumps(mock_bq_data)),
        )
        + api.step_data(
            "Run Bad Devices outlier detection",
            stdout=api.raw_io.output_text("Success"),
        )
        + api.step_data(
            "Read detected anomalies",
            api.file.read_json(mock_results),
        )
    )

    yield (
        api.test("no_anomalies")
        + properties()
        + api.step_data(
            "Read Bad Devices SQL Query",
            api.file.read_text("SELECT 1;"),
        )
        + api.step_data(
            "Query historical telemetry",
            stdout=api.raw_io.output_text(api.json.dumps(mock_bq_data)),
        )
        + api.step_data(
            "Read detected anomalies",
            api.file.read_json(mock_empty_results),
        )
    )
