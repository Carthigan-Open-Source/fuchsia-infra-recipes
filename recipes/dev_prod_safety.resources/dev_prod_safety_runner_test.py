#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Unit tests for Dev vs Prod statistical safety check runner.

To run tests locally:
    python3 recipes/dev_prod_safety.resources/dev_prod_safety_runner_test.py

Or with vpython3 and the pinned spec:
    vpython3 -vpython-spec \
        recipes/dev_prod_safety.resources/dev_prod_safety_runner.vpython3 \
        recipes/dev_prod_safety.resources/dev_prod_safety_runner_test.py

In infra:
    These tests are automatically executed as a recipe verification step in
    recipes/dev_prod_safety.py using vpython3 before running BigQuery queries.
"""

from __future__ import annotations

import json
import tempfile
import unittest

import dev_prod_safety_runner
import pandas as pd
import scipy.stats as stats

# The runner stamps each anomaly with the time of the run. The tests pass
# this value as that time, so that they can assert the full record.
FAKE_TIMESTAMP = "2026-09-18T00:00:00+00:00"

# The two build ids the report links. They differ, so a test fails if the
# Dev link and the Prod link are ever swapped.
DEV_BUILD_ID = "8700000000000000001"
PROD_BUILD_ID = "8700000000000000002"


def coverage_admitting_all(df: pd.DataFrame) -> pd.DataFrame:
    """Build coverage rows that admit every device type in df.

    Most tests exercise the Fisher and Benjamini-Hochberg steps, not the
    coverage gate. They use this so the gate stays out of the way.
    The tests of the gate itself build their own coverage rows.
    """
    return pd.DataFrame(
        [
            {
                "device_type": device_type,
                "prod_groups": 1,
                "covered_groups": 1,
                "prod_runs": 1000,
                "dev_runs": 1000,
            }
            for device_type in df["device_type"].unique()
        ],
        columns=[
            "device_type",
            "prod_groups",
            "covered_groups",
            "prod_runs",
            "dev_runs",
        ],
    )


# 99.97% of the Nelson test groups that run in Prod also run in Dev, but Dev
# has only 8.76% of the Prod runs, so the coverage gate drops Nelson.
# QEMU-arm64 is at 46.71% and stays.
NELSON_INSUFFICIENT_COVERAGE = pd.DataFrame(
    [
        {
            "device_type": "QEMU-arm64",
            "prod_groups": 1018033,
            "covered_groups": 1004824,
            "prod_runs": 192635797,
            "dev_runs": 89976281,
        },
        {
            "device_type": "Nelson-arm64",
            "prod_groups": 6827,
            "covered_groups": 6825,
            "prod_runs": 1532147,
            "dev_runs": 134163,
        },
    ]
)

# Astro runs no Dev tests at all today. It is exempt from the ratio, so
# only MIN_DEV_RUNS stands between Astro and the Fisher test.
ASTRO_WITH_NO_DEV_RUNS = pd.DataFrame(
    [
        {
            "device_type": "Astro-arm64",
            "prod_groups": 2220,
            "covered_groups": 0,
            "prod_runs": 318799,
            "dev_runs": 0,
        }
    ]
)


class TestDevVsProdSafety(unittest.TestCase):
    def test_empty_dataframe(self) -> None:
        df = pd.DataFrame(
            columns=[
                "test_id",
                "variant_hash",
                "device_type",
                "pass_prod",
                "fail_prod",
                "pass_dev",
                "fail_dev",
            ]
        )
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(
            df,
            coverage_admitting_all(df),
            alpha=0.05,
            detected_timestamp=FAKE_TIMESTAMP,
        )
        self.assertEqual(anomalies, [])

    def test_no_dev_failures(self) -> None:
        """When Dev has 0 failures, no anomalies should be flagged."""
        df = pd.DataFrame(
            [
                {
                    "test_id": "test-clean",
                    "variant_hash": "hash-1",
                    "device_type": "Nelson",
                    "pass_prod": 100,
                    "fail_prod": 0,
                    "pass_dev": 20,
                    "fail_dev": 0,
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                }
            ]
        )
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(
            df,
            coverage_admitting_all(df),
            alpha=0.05,
            detected_timestamp=FAKE_TIMESTAMP,
        )
        self.assertEqual(anomalies, [])

    def test_below_minimum_dev_runs_skipped(self) -> None:
        """A test with too few Dev runs cannot produce an anomaly.

        All 4 Dev runs fail and no Prod run fails, so Fisher alone returns
        p = 9.4e-05. Only the absolute floor rejects this row.
        """
        df = pd.DataFrame(
            [
                {
                    "test_id": "test-tiny-sample",
                    "variant_hash": "hash-3",
                    "device_type": "Nelson-arm64",
                    "pass_prod": 20,
                    "fail_prod": 0,
                    "pass_dev": 0,
                    "fail_dev": 4,  # 4 runs, below MIN_DEV_RUNS.
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                }
            ]
        )
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(
            df,
            coverage_admitting_all(df),
            alpha=0.05,
            detected_timestamp=FAKE_TIMESTAMP,
        )
        self.assertEqual(anomalies, [])

    def test_astro_is_not_exempt_from_the_power_floor(self) -> None:
        """Astro obeys MIN_DEV_RUNS like every other device type.

        Astro is exempt from the coverage ratio, for hardware scarcity.
        That exemption belongs to the ratio only. If it reached
        this floor as well, the device type with the least data would have
        no guard at all, and 4 failed Astro runs would raise an anomaly.
        """
        df = pd.DataFrame(
            [
                {
                    "test_id": "test-astro-regression",
                    "variant_hash": "hash-4",
                    "device_type": "Astro-arm64",
                    "pass_prod": 1000,
                    "fail_prod": 0,
                    "pass_dev": 0,
                    "fail_dev": 4,  # 100% fail in Dev, but only 4 runs.
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                }
            ]
        )
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(
            df, ASTRO_WITH_NO_DEV_RUNS, alpha=0.05, detected_timestamp=FAKE_TIMESTAMP
        )
        self.assertEqual(anomalies, [])

    def test_astro_keeps_the_documented_ratio_exemption(self) -> None:
        """Astro reaches the Fisher test although its coverage is 0%.

        This is the other half of the Astro exemption. Every other device
        type at 0% coverage is dropped. Astro is not, so a real
        Astro regression is still reported once it clears MIN_DEV_RUNS.
        """
        df = pd.DataFrame(
            [
                {
                    "test_id": "test-astro-regression",
                    "variant_hash": "hash-4",
                    "device_type": "Astro-arm64",
                    "pass_prod": 1000,
                    "fail_prod": 0,
                    "pass_dev": 0,
                    "fail_dev": 10,  # 10 runs, clear of MIN_DEV_RUNS.
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                }
            ]
        )
        _, expected_p = stats.fisher_exact([[1000, 0], [0, 10]], alternative="greater")
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(
            df, ASTRO_WITH_NO_DEV_RUNS, alpha=0.05, detected_timestamp=FAKE_TIMESTAMP
        )
        self.assertEqual(
            anomalies,
            [
                {
                    "test_id": "test-astro-regression",
                    "variant_hash": "hash-4",
                    "device_type": "Astro-arm64",
                    "observed_rate": 1.0,
                    "peer_rate": 0.0,
                    "p_value": expected_p,
                    "q_value": expected_p,
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                    "detected_timestamp": FAKE_TIMESTAMP,
                }
            ],
        )

    def test_insufficient_coverage_uses_runs_not_groups(self) -> None:
        """The gate divides runs, not test groups.

        99.97% of the Nelson test groups that run in Prod also run in Dev,
        but Dev has only 8.76% of the Prod runs. So a gate on groups would
        admit Nelson, and a gate on runs rejects it. Astro is at 0% on both,
        and the exemption keeps it.
        """
        coverage = pd.DataFrame(
            [
                {
                    "device_type": "QEMU-arm64",
                    "prod_groups": 1018033,
                    "covered_groups": 1004824,
                    "prod_runs": 192635797,
                    "dev_runs": 89976281,  # 46.71%
                },
                {
                    "device_type": "Nelson-arm64",
                    "prod_groups": 6827,
                    "covered_groups": 6825,  # 99.97% of groups
                    "prod_runs": 1532147,
                    "dev_runs": 134163,  # 8.76% of runs
                },
                {
                    "device_type": "Astro-arm64",
                    "prod_groups": 2220,
                    "covered_groups": 0,
                    "prod_runs": 318799,
                    "dev_runs": 0,  # 0%, but exempt
                },
            ]
        )
        self.assertEqual(
            dev_prod_safety_runner.device_types_with_insufficient_coverage(coverage),
            {"Nelson-arm64": "under 10%"},
        )

    def test_device_type_with_insufficient_coverage_is_excluded(self) -> None:
        """An under-sampled device type is dropped whatever the row says.

        This row samples 10% of its own Prod runs, so a gate scoped to one
        test would admit it. Nelson as a whole is at 8.76%, so the coverage
        gate rejects it.
        """
        df = pd.DataFrame(
            [
                {
                    "test_id": "test-nelson-regression",
                    "variant_hash": "hash-5",
                    "device_type": "Nelson-arm64",
                    "pass_prod": 500,
                    "fail_prod": 0,
                    "pass_dev": 0,
                    "fail_dev": 50,  # 50 of 500 is 10% for this row alone.
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                }
            ]
        )
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(
            df,
            NELSON_INSUFFICIENT_COVERAGE,
            alpha=0.05,
            detected_timestamp=FAKE_TIMESTAMP,
        )
        self.assertEqual(anomalies, [])

    def test_excluded_rows_do_not_enter_the_fdr_denominator(self) -> None:
        """A row the gate drops must not make the threshold harsher.

        signal.cm is on a covered device type and gives p = 0.00994. The
        Nelson row is dropped by the gate, so the frame holds one row and
        q equals p. If the dropped row still counted, the denominator would
        be 2, q would rise to 0.0199, and the assertion below would fail.
        """
        df = pd.DataFrame(
            [
                {
                    "test_id": "signal.cm",
                    "variant_hash": "h-signal",
                    "device_type": "QEMU-arm64",
                    "pass_prod": 40,
                    "fail_prod": 0,
                    "pass_dev": 16,
                    "fail_dev": 4,
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                },
                {
                    "test_id": "dropped.cm",
                    "variant_hash": "h-dropped",
                    "device_type": "Nelson-arm64",
                    "pass_prod": 40,
                    "fail_prod": 0,
                    "pass_dev": 19,
                    "fail_dev": 1,
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                },
            ]
        )
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(
            df,
            NELSON_INSUFFICIENT_COVERAGE,
            alpha=0.05,
            detected_timestamp=FAKE_TIMESTAMP,
        )
        self.assertEqual(
            anomalies,
            [
                {
                    "test_id": "signal.cm",
                    "variant_hash": "h-signal",
                    "device_type": "QEMU-arm64",
                    "p_value": 0.009935710111046171,
                    "observed_rate": 0.2,
                    "peer_rate": 0.0,
                    "q_value": 0.009935710111046171,
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                    "detected_timestamp": FAKE_TIMESTAMP,
                }
            ],
        )

    def test_statistically_significant_dev_regression(self) -> None:
        """Assert that a severe Dev regression is flagged with q <= 0.05."""
        df = pd.DataFrame(
            [
                {
                    "test_id": "test-severe-regression",
                    "variant_hash": "hash-4",
                    "device_type": "Vim3-arm64",
                    "pass_prod": 500,
                    "fail_prod": 1,
                    "pass_dev": 50,
                    # 100 Dev runs, well clear of MIN_DEV_RUNS, at a 50%
                    # failure rate against 0.2% in Prod.
                    "fail_dev": 50,
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                }
            ]
        )
        _, expected_p = stats.fisher_exact([[500, 1], [50, 50]], alternative="greater")
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(
            df,
            coverage_admitting_all(df),
            alpha=0.05,
            detected_timestamp=FAKE_TIMESTAMP,
        )
        self.assertEqual(
            anomalies,
            [
                {
                    "test_id": "test-severe-regression",
                    "variant_hash": "hash-4",
                    "device_type": "Vim3-arm64",
                    "observed_rate": 0.5,
                    "peer_rate": 1 / 501,
                    "p_value": expected_p,
                    "q_value": expected_p,
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                    "detected_timestamp": FAKE_TIMESTAMP,
                }
            ],
        )
        self.assertLessEqual(expected_p, 0.05)

    def test_benjamini_hochberg_correction_over_many_tests(self) -> None:
        """Check the FDR correction when several candidates compete.

        Every other test has a single candidate, so m == 1 and the q-value
        equals the p-value. This test uses five candidates so that the rank
        scaling (p * m / rank) and the reverse cumulative minimum that keeps
        the q-values monotonic are both exercised.
        """
        rows = [
            (500, 1, 50, 50),
            (100, 10, 50, 10),
            (100, 10, 50, 9),
            (100, 20, 50, 12),
            (100, 30, 50, 16),
        ]
        df = pd.DataFrame(
            [
                {
                    "test_id": f"test-{i}",
                    "variant_hash": f"hash-{i}",
                    "device_type": "Nelson",
                    "pass_prod": pass_prod,
                    "fail_prod": fail_prod,
                    "pass_dev": pass_dev,
                    "fail_dev": fail_dev,
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                }
                for i, (pass_prod, fail_prod, pass_dev, fail_dev) in enumerate(rows)
            ]
        )

        # alpha=0.3 keeps the three smallest q-values and drops the rest.
        # test-1 and test-2 share a q-value: the raw p * m / rank of test-1 is
        # 0.2829..., but the reverse cumulative minimum pulls it down to the
        # 0.2826... of test-2. test-3 is pulled down to test-4 the same way,
        # which is why both land on 0.4943....
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(
            df, coverage_admitting_all(df), alpha=0.3, detected_timestamp=FAKE_TIMESTAMP
        )
        self.assertEqual(
            anomalies,
            [
                {
                    "test_id": "test-0",
                    "variant_hash": "hash-0",
                    "device_type": "Nelson",
                    "p_value": 1.3209170006426293e-43,
                    "observed_rate": 0.5,
                    "peer_rate": 0.001996007984031936,
                    "q_value": 6.604585003213147e-43,
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                    "detected_timestamp": FAKE_TIMESTAMP,
                },
                {
                    "test_id": "test-1",
                    "variant_hash": "hash-1",
                    "device_type": "Nelson",
                    "p_value": 0.11318314067264258,
                    "observed_rate": 0.16666666666666666,
                    "peer_rate": 0.09090909090909091,
                    "q_value": 0.28269563607243736,
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                    "detected_timestamp": FAKE_TIMESTAMP,
                },
                {
                    "test_id": "test-2",
                    "variant_hash": "hash-2",
                    "device_type": "Nelson",
                    "p_value": 0.1696173816434624,
                    "observed_rate": 0.15254237288135594,
                    "peer_rate": 0.09090909090909091,
                    "q_value": 0.28269563607243736,
                    "latest_failed_dev_build_id": DEV_BUILD_ID,
                    "latest_passed_prod_build_id": PROD_BUILD_ID,
                    "detected_timestamp": FAKE_TIMESTAMP,
                },
            ],
        )

        # With the production alpha only the first test survives, although its
        # raw p-value is not the only one below 0.05 after scaling.
        self.assertEqual(
            [
                a["test_id"]
                for a in dev_prod_safety_runner.analyze_dev_vs_prod(
                    df,
                    coverage_admitting_all(df),
                    0.05,
                    detected_timestamp=FAKE_TIMESTAMP,
                )
            ],
            ["test-0"],
        )


class TestSummaryFormatting(unittest.TestCase):
    def test_format_summary_html_empty(self) -> None:
        self.assertEqual(
            dev_prod_safety_runner.format_summary_html([]),
            "No statistically significant Dev vs Prod regressions detected.",
        )

    def test_format_summary_html_with_anomalies(self) -> None:
        anomalies = [
            {
                "test_id": "test-reg",
                "variant_hash": "hash-1",
                "device_type": "Astro",
                "observed_rate": 0.5,
                "peer_rate": 0.01,
                "p_value": 0.001,
                "q_value": 0.001,
                "latest_failed_dev_build_id": DEV_BUILD_ID,
                "latest_passed_prod_build_id": PROD_BUILD_ID,
                "detected_timestamp": FAKE_TIMESTAMP,
            }
        ]
        self.assertEqual(
            dev_prod_safety_runner.format_summary_html(anomalies),
            "<h4>Dev vs Prod Statistically Significant Regressions (1)</h4>"
            "<table border='1' cellpadding='4' cellspacing='0' "
            "style='border-collapse: collapse;'>"
            "<tr>"
            "<th>Device Type</th>"
            "<th>Test ID</th>"
            "<th>Variant Hash</th>"
            "<th>Dev Fail Rate</th>"
            "<th>Prod Fail Rate</th>"
            "<th>FDR q-value</th>"
            "<th>Evidence</th>"
            "</tr>"
            "<tr>"
            "<td>Astro</td>"
            "<td><code>test-reg</code></td>"
            "<td><code>hash-1</code></td>"
            "<td>50.0%</td>"
            "<td>1.00%</td>"
            "<td>0.0010</td>"
            f"<td><a href='https://ci.chromium.org/ui/b/{DEV_BUILD_ID}' target='_blank'>dev fail</a>"
            f" | <a href='https://ci.chromium.org/ui/b/{PROD_BUILD_ID}' target='_blank'>prod pass</a></td>"
            "</tr>"
            "</table>",
        )

    def test_format_coverage_html_empty(self) -> None:
        """A query with no coverage rows must add nothing to the summary."""
        empty = pd.DataFrame(
            columns=[
                "device_type",
                "prod_groups",
                "covered_groups",
                "prod_runs",
                "dev_runs",
            ]
        )
        self.assertEqual(dev_prod_safety_runner.format_coverage_html(empty), "")

    def test_format_coverage_html_reports_every_gate_verdict(self) -> None:
        """The table must show all three outcomes of the coverage gate.

        This is the reason the table exists. A device type that the check
        cannot see must not look the same as one that passed. Nelson also
        shows why both ratios appear: 99.9% of its test groups run in Dev,
        and it still fails the gate, because only 8.0% of the runs do.
        """
        coverage = pd.DataFrame(
            [
                {
                    "device_type": "QEMU-arm64",
                    "prod_groups": 1000,
                    "covered_groups": 900,
                    "prod_runs": 100000,
                    "dev_runs": 50000,
                },
                {
                    "device_type": "Nelson-arm64",
                    "prod_groups": 1000,
                    "covered_groups": 999,
                    "prod_runs": 10000,
                    "dev_runs": 800,
                },
                {
                    "device_type": "Astro-arm64",
                    "prod_groups": 500,
                    "covered_groups": 0,
                    "prod_runs": 5000,
                    "dev_runs": 0,
                },
            ]
        )
        self.assertEqual(
            dev_prod_safety_runner.format_coverage_html(coverage),
            # 50800 of 115000 runs overall.
            "\n<h4>Dev shard coverage of the Prod workload (44.2%)</h4>"
            "<p>This check can only compare a device type whose Dev shard "
            "runs at least 10% of its Prod runs.</p>"
            "<table border='1' cellpadding='4' cellspacing='0' "
            "style='border-collapse: collapse;'>"
            "<tr>"
            "<th>Device Type</th>"
            "<th>Prod Runs</th>"
            "<th>Dev Runs</th>"
            "<th>Run Coverage</th>"
            "<th>Prod Test Groups</th>"
            "<th>Also Run in Dev</th>"
            "<th>In Comparison?</th>"
            "</tr>"
            # Sorted by Prod runs, so the largest gap is visible first.
            "<tr><td>QEMU-arm64</td><td>100000</td><td>50000</td>"
            "<td>50.0%</td><td>1000</td><td>900</td><td>yes</td></tr>"
            "<tr><td>Nelson-arm64</td><td>10000</td><td>800</td>"
            "<td>8.0%</td><td>1000</td><td>999</td>"
            "<td>no (under 10%)</td></tr>"
            "<tr><td>Astro-arm64</td><td>5000</td><td>0</td>"
            "<td>0.0%</td><td>500</td><td>0</td>"
            "<td>yes (exempt, limited hardware)</td></tr>"
            "</table>",
        )


class TestMainCLI(unittest.TestCase):
    def test_main_cli_empty_data(self) -> None:
        f_in = self.enterContext(tempfile.NamedTemporaryFile("w"))
        json.dump([], f_in)
        f_in.flush()

        f_out = self.enterContext(tempfile.NamedTemporaryFile("r"))

        dev_prod_safety_runner.main(
            ["--input-json", f_in.name, "--output-json", f_out.name],
            now=lambda: FAKE_TIMESTAMP,
        )
        self.assertEqual(
            json.load(f_out),
            {
                "anomalies": [],
                "summary_html": (
                    "No statistically significant Dev vs Prod regressions detected."
                ),
            },
        )

    def test_main_cli_detection(self) -> None:
        """A payload of DETAIL rows only. No coverage row means no exclusion.

        test_main_cli_applies_the_coverage_gate_from_coverage_rows covers the
        payload that carries both kinds of row.
        """
        data = [
            {
                "row_kind": "DETAIL",
                "test_id": "test-cli-reg",
                "variant_hash": "hash-5",
                "device_type": "Nelson-arm64",
                "pass_prod": 500,
                "fail_prod": 0,
                "pass_dev": 20,
                "fail_dev": 30,
                "latest_failed_dev_build_id": DEV_BUILD_ID,
                "latest_passed_prod_build_id": PROD_BUILD_ID,
            }
        ]

        f_in = self.enterContext(tempfile.NamedTemporaryFile("w"))
        json.dump(data, f_in)
        f_in.flush()

        f_out = self.enterContext(tempfile.NamedTemporaryFile("r"))

        dev_prod_safety_runner.main(
            [
                "--input-json",
                f_in.name,
                "--output-json",
                f_out.name,
                "--alpha",
                "0.05",
            ],
            now=lambda: FAKE_TIMESTAMP,
        )
        _, expected_p = stats.fisher_exact([[500, 0], [20, 30]], alternative="greater")
        expected_anomalies = [
            {
                "test_id": "test-cli-reg",
                "variant_hash": "hash-5",
                "device_type": "Nelson-arm64",
                "observed_rate": 0.6,
                "peer_rate": 0.0,
                "p_value": expected_p,
                "q_value": expected_p,
                "latest_failed_dev_build_id": DEV_BUILD_ID,
                "latest_passed_prod_build_id": PROD_BUILD_ID,
                "detected_timestamp": FAKE_TIMESTAMP,
            }
        ]
        self.assertEqual(
            json.load(f_out),
            {
                "anomalies": expected_anomalies,
                # Spelled out, and not built by calling format_summary_html
                # again. Calling the function under test on both sides of the
                # comparison would make this assertion always pass.
                "summary_html": (
                    "<h4>Dev vs Prod Statistically Significant "
                    "Regressions (1)</h4>"
                    "<table border='1' cellpadding='4' cellspacing='0' "
                    "style='border-collapse: collapse;'>"
                    "<tr>"
                    "<th>Device Type</th>"
                    "<th>Test ID</th>"
                    "<th>Variant Hash</th>"
                    "<th>Dev Fail Rate</th>"
                    "<th>Prod Fail Rate</th>"
                    "<th>FDR q-value</th>"
                    "<th>Evidence</th>"
                    "</tr>"
                    "<tr>"
                    "<td>Nelson-arm64</td>"
                    "<td><code>test-cli-reg</code></td>"
                    "<td><code>hash-5</code></td>"
                    "<td>60.0%</td>"
                    "<td>0.00%</td>"
                    "<td>0.0000</td>"
                    f"<td><a href='https://ci.chromium.org/ui/b/{DEV_BUILD_ID}' target='_blank'>dev fail</a>"
                    f" | <a href='https://ci.chromium.org/ui/b/{PROD_BUILD_ID}' target='_blank'>prod pass</a></td>"
                    "</tr>"
                    "</table>"
                ),
            },
        )

    def test_main_cli_applies_the_coverage_gate_from_coverage_rows(self) -> None:
        """End to end over the payload shape that the query really returns.

        The Nelson row would be the strongest signal in this frame, and the
        gate drops it, because the Nelson coverage row reports 8.0%. Only the
        QEMU row survives, and the table states why Nelson left.
        """
        data = [
            {
                "row_kind": "DETAIL",
                "test_id": "test-qemu-reg",
                "variant_hash": "hash-q",
                "device_type": "QEMU-arm64",
                "pass_prod": 500,
                "fail_prod": 0,
                "pass_dev": 20,
                "fail_dev": 30,
                "latest_failed_dev_build_id": DEV_BUILD_ID,
                "latest_passed_prod_build_id": PROD_BUILD_ID,
            },
            {
                "row_kind": "DETAIL",
                "test_id": "test-nelson-reg",
                "variant_hash": "hash-n",
                "device_type": "Nelson-arm64",
                "pass_prod": 500,
                "fail_prod": 0,
                "pass_dev": 0,
                "fail_dev": 50,
                "latest_failed_dev_build_id": DEV_BUILD_ID,
                "latest_passed_prod_build_id": PROD_BUILD_ID,
            },
            {
                "row_kind": "COVERAGE",
                "device_type": "QEMU-arm64",
                "prod_groups": 1000,
                "covered_groups": 900,
                "prod_runs": 100000,
                "dev_runs": 50000,
            },
            {
                "row_kind": "COVERAGE",
                "device_type": "Nelson-arm64",
                "prod_groups": 1000,
                "covered_groups": 999,
                "prod_runs": 10000,
                "dev_runs": 800,
            },
        ]
        f_in = self.enterContext(tempfile.NamedTemporaryFile("w"))
        json.dump(data, f_in)
        f_in.flush()

        f_out = self.enterContext(tempfile.NamedTemporaryFile("r"))

        dev_prod_safety_runner.main(
            ["--input-json", f_in.name, "--output-json", f_out.name],
            now=lambda: FAKE_TIMESTAMP,
        )
        _, expected_p = stats.fisher_exact([[500, 0], [20, 30]], alternative="greater")
        self.assertEqual(
            json.load(f_out),
            {
                "anomalies": [
                    {
                        "test_id": "test-qemu-reg",
                        "variant_hash": "hash-q",
                        "device_type": "QEMU-arm64",
                        "observed_rate": 0.6,
                        "peer_rate": 0.0,
                        "p_value": expected_p,
                        "q_value": expected_p,
                        "latest_failed_dev_build_id": DEV_BUILD_ID,
                        "latest_passed_prod_build_id": PROD_BUILD_ID,
                        "detected_timestamp": FAKE_TIMESTAMP,
                    }
                ],
                "summary_html": (
                    "<h4>Dev vs Prod Statistically Significant "
                    "Regressions (1)</h4>"
                    "<table border='1' cellpadding='4' cellspacing='0' "
                    "style='border-collapse: collapse;'>"
                    "<tr>"
                    "<th>Device Type</th>"
                    "<th>Test ID</th>"
                    "<th>Variant Hash</th>"
                    "<th>Dev Fail Rate</th>"
                    "<th>Prod Fail Rate</th>"
                    "<th>FDR q-value</th>"
                    "<th>Evidence</th>"
                    "</tr>"
                    "<tr>"
                    "<td>QEMU-arm64</td>"
                    "<td><code>test-qemu-reg</code></td>"
                    "<td><code>hash-q</code></td>"
                    "<td>60.0%</td>"
                    "<td>0.00%</td>"
                    "<td>0.0000</td>"
                    f"<td><a href='https://ci.chromium.org/ui/b/{DEV_BUILD_ID}' target='_blank'>dev fail</a>"
                    f" | <a href='https://ci.chromium.org/ui/b/{PROD_BUILD_ID}' target='_blank'>prod pass</a></td>"
                    "</tr>"
                    "</table>"
                    # 50800 of 110000 runs overall.
                    "\n<h4>Dev shard coverage of the Prod workload "
                    "(46.2%)</h4>"
                    "<p>This check can only compare a device type whose Dev "
                    "shard runs at least 10% of its Prod runs.</p>"
                    "<table border='1' cellpadding='4' cellspacing='0' "
                    "style='border-collapse: collapse;'>"
                    "<tr>"
                    "<th>Device Type</th>"
                    "<th>Prod Runs</th>"
                    "<th>Dev Runs</th>"
                    "<th>Run Coverage</th>"
                    "<th>Prod Test Groups</th>"
                    "<th>Also Run in Dev</th>"
                    "<th>In Comparison?</th>"
                    "</tr>"
                    "<tr><td>QEMU-arm64</td><td>100000</td><td>50000</td>"
                    "<td>50.0%</td><td>1000</td><td>900</td>"
                    "<td>yes</td></tr>"
                    "<tr><td>Nelson-arm64</td><td>10000</td><td>800</td>"
                    "<td>8.0%</td><td>1000</td><td>999</td>"
                    "<td>no (under 10%)</td></tr>"
                    "</table>"
                ),
            },
        )

    def test_unknown_row_kind_is_rejected(self) -> None:
        """An unknown row_kind must stop the run, and not become a DETAIL row.

        Without the assertion, one wrong letter in the discriminator drops
        every coverage row. The gate then excludes nothing, and this payload
        reports the Nelson row as an anomaly, with exit status 0.
        """
        data = [
            {
                "row_kind": "DETAIL",
                "test_id": "test-nelson-reg",
                "variant_hash": "hash-n",
                "device_type": "Nelson-arm64",
                "pass_prod": 500,
                "fail_prod": 0,
                "pass_dev": 20,
                "fail_dev": 30,
                "latest_failed_dev_build_id": DEV_BUILD_ID,
                "latest_passed_prod_build_id": PROD_BUILD_ID,
            },
            {
                "row_kind": "COVERAGES",
                "device_type": "Nelson-arm64",
                "prod_groups": 1000,
                "covered_groups": 999,
                "prod_runs": 10000,
                "dev_runs": 800,
            },
        ]
        f_in = self.enterContext(tempfile.NamedTemporaryFile("w"))
        json.dump(data, f_in)
        f_in.flush()

        f_out = self.enterContext(tempfile.NamedTemporaryFile("r"))

        with self.assertRaises(AssertionError) as caught:
            dev_prod_safety_runner.main(
                ["--input-json", f_in.name, "--output-json", f_out.name],
                now=lambda: FAKE_TIMESTAMP,
            )
        self.assertEqual(
            str(caught.exception),
            "unexpected row_kind: ['COVERAGES']",
        )


if __name__ == "__main__":
    unittest.main()
