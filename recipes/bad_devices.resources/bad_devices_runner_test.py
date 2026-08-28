#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Unit tests for Bad Devices outlier detection runner.

To run tests locally:
    python3 recipes/bad_devices.resources/bad_devices_runner_test.py

Or with vpython3 and the pinned spec:
    vpython3 -vpython-spec recipes/bad_devices.resources/bad_devices_runner.vpython3 recipes/bad_devices.resources/bad_devices_runner_test.py

In infra:
    These tests are automatically executed as a recipe verification step in
    recipes/bad_devices.py using vpython3 before running BigQuery queries.
"""

from __future__ import annotations

import json
import tempfile
import unittest

import bad_devices_runner
import numpy as np
import pandas as pd


class TestBetaBinomialBOCD(unittest.TestCase):
    def test_bocd_update(self) -> None:
        detector = bad_devices_runner.BetaBinomialBOCD(
            prior_pass_count=98.0,
            prior_fail_count=2.0,
            p_transition=1.0 / 30.0,
        )
        detector.update(successes=10, total=10)
        self.assertEqual(len(detector._run_length_dist), 2)
        self.assertAlmostEqual(np.sum(detector._run_length_dist), 1.0)

        detector.update(successes=10, total=10)
        self.assertEqual(len(detector._run_length_dist), 3)
        self.assertAlmostEqual(np.sum(detector._run_length_dist), 1.0)

        # Introduce a sudden failure spike on Day 3
        detector.update(successes=0, total=10)
        self.assertEqual(len(detector._run_length_dist), 4)
        self.assertAlmostEqual(np.sum(detector._run_length_dist), 1.0)
        # Probability of a recent 1-day run length should exceed older 2-day run length
        self.assertGreater(detector._run_length_dist[1], detector._run_length_dist[2])


class TestRunForwardBOCD(unittest.TestCase):
    def test_run_forward_bocd_healthy_sequence(self) -> None:
        df_bot = pd.DataFrame(
            [
                {"run_date": f"2026-07-{i:02d}", "passes": 10, "total_tasks": 10}
                for i in range(1, 15)
            ]
        )
        r_max = bad_devices_runner.run_forward_bocd(df_bot)
        self.assertIsInstance(r_max, int)
        self.assertEqual(r_max, 14)

    def test_bocd_step_function_changepoint_detection(self) -> None:
        """Assert that BOCD crops older healthy history when a failure changepoint occurs.

        We feed 15 days of healthy execution (9/10 passes) followed by a sudden regime shift
        to 5 days of severe hardware failure (2/10 passes). BOCD should identify the most
        recent regime window as exactly 5 days.
        """
        records = []
        # 15 days of healthy performance
        for i in range(1, 16):
            records.append(
                {"run_date": f"2026-07-{i:02d}", "passes": 9, "total_tasks": 10}
            )
        # 5 days of severe hardware failure step-change
        for i in range(16, 21):
            records.append(
                {"run_date": f"2026-07-{i:02d}", "passes": 2, "total_tasks": 10}
            )

        df_bot = pd.DataFrame(records)
        r_max = bad_devices_runner.run_forward_bocd(df_bot)
        # The expected post-changepoint window isolates exactly the 5 degraded days.
        self.assertEqual(r_max, 5)

    def test_bocd_steady_timeline_no_cropping(self) -> None:
        """Assert that when no changepoint occurs, BOCD preserves the long steady history."""
        records = [
            {"run_date": f"2026-07-{i:02d}", "passes": 9, "total_tasks": 10}
            for i in range(1, 21)
        ]
        df_bot = pd.DataFrame(records)
        r_max = bad_devices_runner.run_forward_bocd(df_bot)
        # Steady healthy timeline should retain the full 20 days.
        self.assertEqual(r_max, 20)

    def test_bocd_recovery_after_failure_spurt(self) -> None:
        """Assert that when a device recovers after hardware repair, BOCD isolates the recovery window."""
        records = []
        # 5 healthy days
        for i in range(1, 6):
            records.append(
                {"run_date": f"2026-07-{i:02d}", "passes": 9, "total_tasks": 10}
            )
        # 5 bad failure days (hardware break)
        for i in range(6, 11):
            records.append(
                {"run_date": f"2026-07-{i:02d}", "passes": 0, "total_tasks": 10}
            )
        # 10 recovered healthy days up to present day
        for i in range(11, 21):
            records.append(
                {"run_date": f"2026-07-{i:02d}", "passes": 10, "total_tasks": 10}
            )

        df_bot = pd.DataFrame(records)
        r_max = bad_devices_runner.run_forward_bocd(df_bot)
        # Should isolate the recent 10 healthy recovered days.
        self.assertEqual(r_max, 10)

    def test_bocd_intermittent_zero_task_days(self) -> None:
        """Assert that days with zero tasks do not break sequence updates or cause NaNs."""
        records = []
        for i in range(1, 15):
            passes = 0 if i % 4 == 0 else 10
            total = 0 if i % 4 == 0 else 10
            records.append(
                {"run_date": f"2026-07-{i:02d}", "passes": passes, "total_tasks": total}
            )
        df_bot = pd.DataFrame(records)
        r_max = bad_devices_runner.run_forward_bocd(df_bot)
        self.assertIsInstance(r_max, int)
        self.assertGreaterEqual(r_max, 1)


class TestRunPipeline(unittest.TestCase):
    def test_empty_dataframe(self) -> None:
        df = pd.DataFrame(columns=bad_devices_runner.COLUMNS)
        anomalies = bad_devices_runner.run_pipeline(df, alpha=0.05)
        self.assertEqual(anomalies, [])

    def test_single_bot_skipped(self) -> None:
        # Peer comparison requires at least 2 active bots
        records = [
            {
                "bot_id": "bot-1",
                "test_id": "test-A",
                "variant_hash": "var-1",
                "project": "turquoise",
                "builder": "builder-1",
                "test_environment": "env-1",
                "run_date": f"2026-07-{i:02d}",
                "passes": 10,
                "failures": 0,
                "total_tasks": 10,
                "latest_failed_task_id": "",
                "latest_failed_build_id": "",
            }
            for i in range(1, 10)
        ]
        df = pd.DataFrame(records)
        anomalies = bad_devices_runner.run_pipeline(df, alpha=0.05)
        self.assertEqual(anomalies, [])

    def test_uniform_success_no_outlier(self) -> None:
        # All bots pass 100% of tasks -> no statistical outliers
        records = []
        for bot in ["bot-1", "bot-2", "bot-3"]:
            for i in range(1, 10):
                records.append(
                    {
                        "bot_id": bot,
                        "test_id": "test-A",
                        "variant_hash": "var-1",
                        "project": "turquoise",
                        "builder": "builder-1",
                        "test_environment": "env-1",
                        "run_date": f"2026-07-{i:02d}",
                        "passes": 10,
                        "failures": 0,
                        "total_tasks": 10,
                        "latest_failed_task_id": "",
                        "latest_failed_build_id": "",
                    }
                )
        df = pd.DataFrame(records)
        anomalies = bad_devices_runner.run_pipeline(df, alpha=0.05)
        self.assertEqual(anomalies, [])

    def test_detects_bad_bot_outlier(self) -> None:
        # bot-1: 100% pass (0 failures)
        # bot-2: 100% pass (0 failures)
        # bot-3: 100% pass (0 failures)
        # bot-bad: 80% failure rate across 10 days (FAILING status)
        records = []
        days = 10
        for i in range(1, days + 1):
            date_str = f"2026-07-{i:02d}"
            for healthy_bot in ["bot-1", "bot-2", "bot-3"]:
                records.append(
                    {
                        "bot_id": healthy_bot,
                        "test_id": "test-flaky-hw",
                        "variant_hash": "v1",
                        "project": "turquoise",
                        "builder": "ci-builder",
                        "test_environment": "Astro",
                        "run_date": date_str,
                        "passes": 100,
                        "failures": 0,
                        "total_tasks": 100,
                        "latest_failed_task_id": "",
                        "latest_failed_build_id": "",
                    }
                )
            records.append(
                {
                    "bot_id": "bot-bad",
                    "test_id": "test-flaky-hw",
                    "variant_hash": "v1",
                    "project": "turquoise",
                    "builder": "ci-builder",
                    "test_environment": "Astro",
                    "run_date": date_str,
                    "passes": 20,
                    "failures": 80,
                    "total_tasks": 100,
                    "latest_failed_task_id": f"task-{i}",
                    "latest_failed_build_id": f"build-{i}",
                }
            )

        df = pd.DataFrame(records)
        anomalies = bad_devices_runner.run_pipeline(df, alpha=0.05)
        self.assertEqual(len(anomalies), 1)
        anomaly = anomalies[0]
        self.assertEqual(anomaly["bot_id"], "bot-bad")
        self.assertEqual(anomaly["test_id"], "test-flaky-hw")
        self.assertEqual(anomaly["project"], "turquoise")
        self.assertEqual(anomaly["recent_status"], "FAILING")
        self.assertEqual(anomaly["latest_failed_task_id"], "task-10")
        self.assertEqual(anomaly["latest_failed_build_id"], "build-10")
        self.assertGreater(anomaly["statistical_residual"], 1.96)
        self.assertLessEqual(anomaly["q_value"], 0.05)

    def test_detects_bad_bot_with_compressed_healthy_peers(self) -> None:
        """Assert that single-row summary records for zero-failure healthy bots are correctly processed."""
        records = [
            # Compressed single-row healthy peers
            {
                "bot_id": "bot-1",
                "test_id": "test-compressed-peers",
                "variant_hash": "v1",
                "project": "turquoise",
                "builder": "ci-builder",
                "test_environment": "Nelson",
                "run_date": "2026-08-20",
                "passes": 1000,
                "failures": 0,
                "total_tasks": 1000,
                "latest_failed_task_id": "",
                "latest_failed_build_id": "",
            },
            {
                "bot_id": "bot-2",
                "test_id": "test-compressed-peers",
                "variant_hash": "v1",
                "project": "turquoise",
                "builder": "ci-builder",
                "test_environment": "Nelson",
                "run_date": "2026-08-20",
                "passes": 1000,
                "failures": 0,
                "total_tasks": 1000,
                "latest_failed_task_id": "",
                "latest_failed_build_id": "",
            },
        ]
        # Failing bot with full daily timeline
        for i in range(1, 11):
            records.append(
                {
                    "bot_id": "bot-failing",
                    "test_id": "test-compressed-peers",
                    "variant_hash": "v1",
                    "project": "turquoise",
                    "builder": "ci-builder",
                    "test_environment": "Nelson",
                    "run_date": f"2026-08-{i:02d}",
                    "passes": 20,
                    "failures": 80,
                    "total_tasks": 100,
                    "latest_failed_task_id": f"task-{i}",
                    "latest_failed_build_id": f"build-{i}",
                }
            )

        df = pd.DataFrame(records)
        anomalies = bad_devices_runner.run_pipeline(df, alpha=0.05)
        self.assertEqual(len(anomalies), 1)
        anomaly = anomalies[0]
        self.assertEqual(anomaly["bot_id"], "bot-failing")
        self.assertEqual(anomaly["recent_status"], "FAILING")
        self.assertEqual(anomaly["latest_failed_task_id"], "task-10")
        self.assertEqual(anomaly["latest_failed_build_id"], "build-10")

    def test_detects_recovering_bot_status(self) -> None:
        # bot-bad experiences a 10% failure rate on Days 1-9, but on Day 10 has
        # 10 passes and 0 failures. BOCD's stable window spans all 10 days,
        # flagging it as an anomaly, while recent_status detects RECOVERING.
        records = []
        days = 10
        for i in range(1, days + 1):
            date_str = f"2026-07-{i:02d}"
            for healthy_bot in ["bot-1", "bot-2", "bot-3"]:
                records.append(
                    {
                        "bot_id": healthy_bot,
                        "test_id": "test-flaky-hw",
                        "variant_hash": "v1",
                        "project": "turquoise",
                        "builder": "ci-builder",
                        "test_environment": "Astro",
                        "run_date": date_str,
                        "passes": 100,
                        "failures": 0,
                        "total_tasks": 100,
                        "latest_failed_task_id": "",
                        "latest_failed_build_id": "",
                    }
                )
            if i < days:
                records.append(
                    {
                        "bot_id": "bot-bad",
                        "test_id": "test-flaky-hw",
                        "variant_hash": "v1",
                        "project": "turquoise",
                        "builder": "ci-builder",
                        "test_environment": "Astro",
                        "run_date": date_str,
                        "passes": 90,
                        "failures": 10,
                        "total_tasks": 100,
                        "latest_failed_task_id": f"task-{i}",
                        "latest_failed_build_id": f"build-{i}",
                    }
                )
            else:
                # Day 10: 10 passes, 0 failures (RECOVERING)
                records.append(
                    {
                        "bot_id": "bot-bad",
                        "test_id": "test-flaky-hw",
                        "variant_hash": "v1",
                        "project": "turquoise",
                        "builder": "ci-builder",
                        "test_environment": "Astro",
                        "run_date": date_str,
                        "passes": 10,
                        "failures": 0,
                        "total_tasks": 10,
                        "latest_failed_task_id": "",
                        "latest_failed_build_id": "",
                    }
                )

        df = pd.DataFrame(records)
        anomalies = bad_devices_runner.run_pipeline(df, alpha=0.05)
        self.assertEqual(len(anomalies), 1)
        anomaly = anomalies[0]
        self.assertEqual(anomaly["bot_id"], "bot-bad")
        self.assertEqual(anomaly["recent_status"], "RECOVERING")
        self.assertEqual(anomaly["latest_failed_task_id"], "task-9")
        self.assertEqual(anomaly["latest_failed_build_id"], "build-9")


class TestSummaryFormatting(unittest.TestCase):
    def test_group_by_and_summarize_bots(self) -> None:
        anomalies = [
            {
                "bot_id": "bot-1",
                "test_id": "test-A",
                "test_environment": "Astro",
                "builder": "builder-1",
                "statistical_residual": 2.5,
                "observed_rate": 0.3,
                "peer_rate": 0.05,
                "recent_status": "RECOVERING",
                "latest_failed_task_id": "task-1",
                "latest_failed_build_id": "build-1",
                "q_value": 0.01,
                "stable_window_days": 10,
                "project": "turquoise",
            },
            {
                "bot_id": "bot-1",
                "test_id": "test-B",
                "test_environment": "Astro",
                "builder": "builder-2",
                "statistical_residual": 4.5,
                "observed_rate": 0.6,
                "peer_rate": 0.05,
                "recent_status": "FAILING",
                "latest_failed_task_id": "task-2",
                "latest_failed_build_id": "build-2",
                "q_value": 0.001,
                "stable_window_days": 5,
                "project": "turquoise",
            },
        ]
        unique_bots = bad_devices_runner.summarize_bots(anomalies)
        self.assertEqual(
            unique_bots,
            [
                {
                    "bot_id": "bot-1",
                    "status": "FAILING",
                    "test_environment": "Astro",
                    "anomaly_count": 2,
                    "max_residual": 4.5,
                    "worst_fail_rate": 0.6,
                    "peer_rate": 0.05,
                    "worst_test": "test-B",
                    "builder": "builder-2",
                }
            ],
        )

        html = bad_devices_runner.format_summary_html(unique_bots, anomalies)
        self.assertIn("Table 1: Unique Bad Bots Summary (1 Bots)", html)
        self.assertIn(
            "Table 2: All Detected Outlier Test Anomalies (2 Test Anomalies)",
            html,
        )
        self.assertIn("bot-1", html)
        self.assertIn("test-A", html)
        self.assertIn("test-B", html)

    def test_format_summary_html_empty(self) -> None:
        html = bad_devices_runner.format_summary_html([], [])
        self.assertEqual(html, "No persistent bot outliers detected.")


class TestMainCLI(unittest.TestCase):
    def test_main_cli_empty_data(self) -> None:
        f_in = self.enterContext(tempfile.NamedTemporaryFile("w"))
        json.dump([], f_in)
        f_in.flush()

        f_out = self.enterContext(tempfile.NamedTemporaryFile("r"))

        bad_devices_runner.main(
            ["--input-json", f_in.name, "--output-json", f_out.name]
        )
        res = json.load(f_out)
        self.assertEqual(
            res,
            {
                "anomalies": [],
                "unique_bots": [],
                "summary_html": "No persistent bot outliers detected.",
            },
        )


if __name__ == "__main__":
    unittest.main()
