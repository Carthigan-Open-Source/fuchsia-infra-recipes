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
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(df, alpha=0.05)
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
                }
            ]
        )
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(df, alpha=0.05)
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
                }
            ]
        )
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(df, alpha=0.05)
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
                }
            ]
        )
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(df, alpha=0.05)
        self.assertEqual(anomalies, [])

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
                }
            ]
        )
        _, expected_p = stats.fisher_exact([[500, 1], [50, 50]], alternative="greater")
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(df, alpha=0.05)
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
                }
                for i, (pass_prod, fail_prod, pass_dev, fail_dev) in enumerate(rows)
            ]
        )

        # alpha=0.3 keeps the three smallest q-values and drops the rest.
        # test-1 and test-2 share a q-value: the raw p * m / rank of test-1 is
        # 0.2829..., but the reverse cumulative minimum pulls it down to the
        # 0.2826... of test-2. test-3 is pulled down to test-4 the same way,
        # which is why both land on 0.4943....
        anomalies = dev_prod_safety_runner.analyze_dev_vs_prod(df, alpha=0.3)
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
                },
                {
                    "test_id": "test-1",
                    "variant_hash": "hash-1",
                    "device_type": "Nelson",
                    "p_value": 0.11318314067264258,
                    "observed_rate": 0.16666666666666666,
                    "peer_rate": 0.09090909090909091,
                    "q_value": 0.28269563607243736,
                },
                {
                    "test_id": "test-2",
                    "variant_hash": "hash-2",
                    "device_type": "Nelson",
                    "p_value": 0.1696173816434624,
                    "observed_rate": 0.15254237288135594,
                    "peer_rate": 0.09090909090909091,
                    "q_value": 0.28269563607243736,
                },
            ],
        )

        # With the production alpha only the first test survives, although its
        # raw p-value is not the only one below 0.05 after scaling.
        self.assertEqual(
            [
                a["test_id"]
                for a in dev_prod_safety_runner.analyze_dev_vs_prod(df, 0.05)
            ],
            ["test-0"],
        )


class TestMainCLI(unittest.TestCase):
    def test_main_cli_empty_data(self) -> None:
        f_in = self.enterContext(tempfile.NamedTemporaryFile("w"))
        json.dump([], f_in)
        f_in.flush()

        f_out = self.enterContext(tempfile.NamedTemporaryFile("r"))

        dev_prod_safety_runner.main(
            ["--input-json", f_in.name, "--output-json", f_out.name]
        )
        self.assertEqual(json.load(f_out), [])

    def test_main_cli_detection(self) -> None:
        data = [
            {
                "test_id": "test-cli-reg",
                "variant_hash": "hash-5",
                "device_type": "Nelson",
                "pass_prod": 500,
                "fail_prod": 0,
                "pass_dev": 20,
                "fail_dev": 30,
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
            ]
        )
        _, expected_p = stats.fisher_exact([[500, 0], [20, 30]], alternative="greater")
        self.assertEqual(
            json.load(f_out),
            [
                {
                    "test_id": "test-cli-reg",
                    "variant_hash": "hash-5",
                    "device_type": "Nelson",
                    "observed_rate": 0.6,
                    "peer_rate": 0.0,
                    "p_value": expected_p,
                    "q_value": expected_p,
                }
            ],
        )


if __name__ == "__main__":
    unittest.main()
