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


def shared_failure_detail() -> pd.DataFrame:
    """Query rows: two tests that failed in the same Dev builds, and two others.

    test-a and test-b agree on every field of SHARED_FAILURE_KEY. test-b ran
    in one more passing Dev build, which does not matter. test-c ran on
    another Dev builder. test-d is a query row with no anomaly.
    """
    return pd.DataFrame(
        [
            ("test-a", "Vim3-arm64", "core.vim3", 19, 5, DEV_BUILD_ID),
            ("test-b", "Vim3-arm64", "core.vim3", 20, 5, DEV_BUILD_ID),
            ("test-c", "Vim3-arm64", "core.vim3-other", 19, 5, DEV_BUILD_ID),
            ("test-d", "Vim3-arm64", "core.vim3", 19, 5, DEV_BUILD_ID),
        ],
        columns=[
            "test_id",
            "device_type",
            "dev_builder",
            "pass_dev",
            "fail_dev",
            "latest_failed_dev_build_id",
        ],
    ).assign(variant_hash="hash-v")


def shared_failure_anomaly(
    test_id: str, observed_rate: float, peer_rate: float
) -> dict:
    """An anomaly record with the fields that group_shared_failures reads."""
    return {
        "test_id": test_id,
        "variant_hash": "hash-v",
        "device_type": "Vim3-arm64",
        "observed_rate": observed_rate,
        "peer_rate": peer_rate,
        "q_value": 0.02,
        "latest_failed_dev_build_id": DEV_BUILD_ID,
    }


# The group that test-a and test-b form in the tests below.
SHARED_GROUP = {
    "device_type": "Vim3-arm64",
    "dev_builder": "core.vim3",
    "fail_dev": 5,
    "latest_failed_dev_build_id": DEV_BUILD_ID,
    "test_count": 2,
    "min_dev_rate": 5 / 25,
    "max_dev_rate": 5 / 24,
    "max_peer_rate": 0.01,
    "max_q_value": 0.02,
    "anomalies": [
        shared_failure_anomaly("test-a", 5 / 24, 0.0),
        shared_failure_anomaly("test-b", 5 / 25, 0.01),
    ],
}


class TestSharedFailures(unittest.TestCase):
    def test_rows_with_the_same_dev_failures_form_one_group(self) -> None:
        """test-a and test-b group. test-c has another builder, so it does not.

        test-d has no anomaly, so it is not counted. The anomalies are given
        out of order, and the group lists them by test ID.
        """
        anomalies = [
            shared_failure_anomaly("test-b", 5 / 25, 0.01),
            shared_failure_anomaly("test-c", 5 / 24, 0.0),
            shared_failure_anomaly("test-a", 5 / 24, 0.0),
        ]
        self.assertEqual(
            dev_prod_safety_runner.group_shared_failures(
                shared_failure_detail(), anomalies
            ),
            [SHARED_GROUP],
        )

    def test_no_anomalies_give_no_groups(self) -> None:
        self.assertEqual(
            dev_prod_safety_runner.group_shared_failures(shared_failure_detail(), []),
            [],
        )

    def test_ungrouped_anomalies_keeps_the_others_in_order(self) -> None:
        test_c = shared_failure_anomaly("test-c", 5 / 24, 0.0)
        test_e = shared_failure_anomaly("test-e", 5 / 24, 0.0)
        anomalies = [test_e, *SHARED_GROUP["anomalies"], test_c]
        self.assertEqual(
            dev_prod_safety_runner.ungrouped_anomalies(anomalies, [SHARED_GROUP]),
            [test_e, test_c],
        )

    def test_format_shared_failures_html_empty(self) -> None:
        self.assertEqual(dev_prod_safety_runner.format_shared_failures_html([]), "")

    def test_format_shared_failures_html(self) -> None:
        self.assertEqual(
            dev_prod_safety_runner.format_shared_failures_html([SHARED_GROUP]),
            (
                "<h4>Shared Dev Failures (1)</h4>"
                "<p>The tests in each group failed in the same Dev builds, so they "
                "likely share one cause.</p>"
                "<ul>"
                "<li><b>2 tests</b> on Vim3-arm64 failed together in the same 5 Dev "
                "builds of <code>core.vim3</code> (Dev fail rate 20.0% to 20.8%, "
                "Prod fail rate at most 1.00%, q-value at most 0.0200). Latest Dev "
                f"failure: <a href='https://ci.chromium.org/ui/b/{DEV_BUILD_ID}' "
                f"target='_blank'>{DEV_BUILD_ID}</a>."
                "<details><summary>Show the 2 tests</summary><ul>"
                "<li><a href='https://ci.chromium.org/ui/test/turquoise/test-a' "
                "target='_blank'><code>test-a</code></a></li>"
                "<li><a href='https://ci.chromium.org/ui/test/turquoise/test-b' "
                "target='_blank'><code>test-b</code></a></li>"
                "</ul></details></li>"
                "</ul>"
            ),
        )


# Test results set these strings, and anyone who lands code can shape them.
# The report must show them as text, and never as HTML.
EVIL = "</code></a><script>alert('x')</script>"
EVIL_ESCAPED = (
    "&lt;/code&gt;&lt;/a&gt;&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;"
)


class TestHtmlEscaping(unittest.TestCase):
    def test_history_link_html_escapes_the_test_id(self) -> None:
        """The text is escaped, and the URL path is percent-encoded."""
        self.assertEqual(
            dev_prod_safety_runner.history_link_html(EVIL),
            "<a href='https://ci.chromium.org/ui/test/turquoise/"
            "%3C%2Fcode%3E%3C%2Fa%3E%3Cscript%3Ealert%28%27x%27%29%3C%2Fscript%3E' "
            f"target='_blank'><code>{EVIL_ESCAPED}</code></a>",
        )

    def test_every_section_escapes_values_from_the_query(self) -> None:
        anomaly = {
            "test_id": EVIL,
            "variant_hash": EVIL,
            "device_type": EVIL,
            "observed_rate": 0.5,
            "peer_rate": 0.0,
            "p_value": 0.001,
            "q_value": 0.001,
            "latest_failed_dev_build_id": EVIL,
            "latest_passed_prod_build_id": EVIL,
            "detected_timestamp": FAKE_TIMESTAMP,
        }
        group = {
            **SHARED_GROUP,
            "device_type": EVIL,
            "dev_builder": EVIL,
            "latest_failed_dev_build_id": EVIL,
            "anomalies": [anomaly, {**anomaly, "test_id": EVIL + "2"}],
        }
        coverage = pd.DataFrame(
            [
                {
                    "device_type": EVIL,
                    "prod_groups": 10,
                    "covered_groups": 5,
                    "prod_runs": 100,
                    "dev_runs": 50,
                }
            ]
        )
        sections = {
            "summary": dev_prod_safety_runner.format_summary_html(
                [anomaly], alpha=0.05, shared_tests=0
            ),
            "shared": dev_prod_safety_runner.format_shared_failures_html([group]),
            "coverage": dev_prod_safety_runner.format_coverage_html(coverage),
        }
        for name, section in sections.items():
            with self.subTest(section=name):
                self.assertNotIn("<script>", section)
                self.assertNotIn("</code></a><script>", section)
                self.assertIn(EVIL_ESCAPED, section)


class TestSummaryFormatting(unittest.TestCase):
    def test_format_summary_html_empty(self) -> None:
        self.assertEqual(
            dev_prod_safety_runner.format_summary_html([], alpha=0.05, shared_tests=0),
            "No statistically significant Dev vs Prod regressions detected.",
        )

    def test_format_summary_html_with_anomalies(self) -> None:
        anomalies = [
            {
                "test_id": "fuchsia-pkg://fuchsia.com/foo#meta/foo.cm",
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
            dev_prod_safety_runner.format_summary_html(
                anomalies, alpha=0.05, shared_tests=0
            ),
            "<h4>Dev vs Prod Statistically Significant Regressions (1)</h4>"
            "<p><b>Variant Hash:</b> the Prod builder configuration of the test. "
            "<b>Dev / Prod Fail Rate:</b> the share of builds in which the test "
            "failed at least once (flakes count). <b>FDR q-value:</b> how likely "
            "the gap between Dev and Prod is to be chance, corrected for testing "
            "many tests. A row is listed when q &le; 0.05.</p>"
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
            "<td style='max-width: 400px; word-break: break-all;'>"
            "<a href='https://ci.chromium.org/ui/test/turquoise/"
            "fuchsia-pkg%3A%2F%2Ffuchsia.com%2Ffoo%23meta%2Ffoo.cm' "
            "target='_blank'><code>fuchsia-pkg://fuchsia.com/foo#meta/foo.cm</code></a></td>"
            "<td><code>hash-1</code></td>"
            "<td>50.0%</td>"
            "<td>1.00%</td>"
            "<td>0.0010</td>"
            f"<td><a href='https://ci.chromium.org/ui/b/{DEV_BUILD_ID}' target='_blank'>dev fail</a>"
            f" | <a href='https://ci.chromium.org/ui/b/{PROD_BUILD_ID}' target='_blank'>prod pass</a></td>"
            "</tr>"
            "</table>",
        )

    def test_format_summary_html_all_shared(self) -> None:
        """Every anomaly is in a shared failure group, so no table is needed."""
        self.assertEqual(
            dev_prod_safety_runner.format_summary_html([], alpha=0.05, shared_tests=2),
            "",
        )

    def test_format_summary_html_titles_the_other_regressions(self) -> None:
        """Next to a shared failure group, the table says it holds the rest."""
        anomaly = {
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
        html = dev_prod_safety_runner.format_summary_html(
            [anomaly], alpha=0.05, shared_tests=2
        )
        self.assertEqual(
            html[: html.index("<p>")], "<h4>Other Dev vs Prod Regressions (1)</h4>"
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
            "runs at least 10% of its Prod runs."
            " <b>Runs:</b> builds in which each test ran, added up over all tests. "
            "<b>Test groups:</b> one test in one builder configuration. "
            "<b>Also Run in Dev:</b> test groups that ran at least once on Dev; only "
            "these can be compared.</p>"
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
                "shared_failure_tests": 0,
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
                "shared_failure_tests": 0,
                # Spelled out, and not built by calling format_summary_html
                # again. Calling the function under test on both sides of the
                # comparison would make this assertion always pass.
                "summary_html": (
                    "<h4>Dev vs Prod Statistically Significant "
                    "Regressions (1)</h4>"
                    "<p><b>Variant Hash:</b> the Prod builder configuration of the test. "
                    "<b>Dev / Prod Fail Rate:</b> the share of builds in which the test "
                    "failed at least once (flakes count). <b>FDR q-value:</b> how likely "
                    "the gap between Dev and Prod is to be chance, corrected for testing "
                    "many tests. A row is listed when q &le; 0.05.</p>"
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
                    "<td style='max-width: 400px; word-break: break-all;'>"
                    "<a href='https://ci.chromium.org/ui/test/turquoise/test-cli-reg' "
                    "target='_blank'><code>test-cli-reg</code></a></td>"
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

    def test_main_cli_lists_a_shared_failure_once(self) -> None:
        """Two tests that failed in the same Dev builds form one group.

        Both are in the group, so the summary has the group line and no
        regression table.
        """
        data = [
            {
                "row_kind": "DETAIL",
                "test_id": test_id,
                "variant_hash": "hash-v",
                "device_type": "Vim3-arm64",
                "pass_prod": 99,
                "fail_prod": 1,
                "pass_dev": 19,
                "fail_dev": 5,
                "latest_failed_dev_build_id": DEV_BUILD_ID,
                "latest_passed_prod_build_id": PROD_BUILD_ID,
                "dev_builder": "core.vim3",
            }
            for test_id in ("test-a", "test-b")
        ]

        f_in = self.enterContext(tempfile.NamedTemporaryFile("w"))
        json.dump(data, f_in)
        f_in.flush()

        f_out = self.enterContext(tempfile.NamedTemporaryFile("r"))

        dev_prod_safety_runner.main(
            ["--input-json", f_in.name, "--output-json", f_out.name],
            now=lambda: FAKE_TIMESTAMP,
        )
        # Both rows have the same counts, so both p-values are equal, and the
        # Benjamini-Hochberg q-value of each is that p-value.
        _, expected_p = stats.fisher_exact([[99, 1], [19, 5]], alternative="greater")
        expected_anomalies = [
            {
                "test_id": test_id,
                "variant_hash": "hash-v",
                "device_type": "Vim3-arm64",
                "observed_rate": 5 / 24,
                "peer_rate": 0.01,
                "p_value": expected_p,
                "q_value": expected_p,
                "latest_failed_dev_build_id": DEV_BUILD_ID,
                "latest_passed_prod_build_id": PROD_BUILD_ID,
                "detected_timestamp": FAKE_TIMESTAMP,
            }
            for test_id in ("test-a", "test-b")
        ]
        self.assertEqual(
            json.load(f_out),
            {
                "anomalies": expected_anomalies,
                "shared_failure_tests": 2,
                "summary_html": (
                    "<h4>Shared Dev Failures (1)</h4>"
                    "<p>The tests in each group failed in the same Dev builds, so "
                    "they likely share one cause.</p>"
                    "<ul>"
                    "<li><b>2 tests</b> on Vim3-arm64 failed together in the same 5 "
                    "Dev builds of <code>core.vim3</code> (Dev fail rate 20.8%, Prod "
                    f"fail rate at most 1.00%, q-value at most {expected_p:.4f}). "
                    "Latest Dev failure: "
                    f"<a href='https://ci.chromium.org/ui/b/{DEV_BUILD_ID}' "
                    f"target='_blank'>{DEV_BUILD_ID}</a>."
                    "<details><summary>Show the 2 tests</summary><ul>"
                    "<li><a href='https://ci.chromium.org/ui/test/turquoise/test-a' "
                    "target='_blank'><code>test-a</code></a></li>"
                    "<li><a href='https://ci.chromium.org/ui/test/turquoise/test-b' "
                    "target='_blank'><code>test-b</code></a></li>"
                    "</ul></details></li>"
                    "</ul>"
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
                "shared_failure_tests": 0,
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
                    "<p><b>Variant Hash:</b> the Prod builder configuration of the test. "
                    "<b>Dev / Prod Fail Rate:</b> the share of builds in which the test "
                    "failed at least once (flakes count). <b>FDR q-value:</b> how likely "
                    "the gap between Dev and Prod is to be chance, corrected for testing "
                    "many tests. A row is listed when q &le; 0.05.</p>"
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
                    "<td style='max-width: 400px; word-break: break-all;'>"
                    "<a href='https://ci.chromium.org/ui/test/turquoise/test-qemu-reg' "
                    "target='_blank'><code>test-qemu-reg</code></a></td>"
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
                    "shard runs at least 10% of its Prod runs."
                    " <b>Runs:</b> builds in which each test ran, added up over all tests. "
                    "<b>Test groups:</b> one test in one builder configuration. "
                    "<b>Also Run in Dev:</b> test groups that ran at least once on Dev; only "
                    "these can be compared.</p>"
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
