#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Dev vs Prod Statistical Safety Check Runner.

Compares test failure rates between the Dev shard (global.dev.ci) and Prod
shard (global.ci) across critical builders using One-Sided Fisher's Exact tests
and Benjamini-Hochberg False Discovery Rate (FDR) control.

References:
- Design Doc:
  https://docs.google.com/document/d/1xu9mt2wJB9cGfr38C3tAIZUQDBZ7vElPkAjCn3OXqFE/edit
- Fisher's Exact Test:
  https://en.wikipedia.org/wiki/Fisher%27s_exact_test
- Benjamini-Hochberg Procedure:
  https://en.wikipedia.org/wiki/False_discovery_rate#Benjamini%E2%80%93Hochberg_procedure
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence

import numpy as np
import pandas as pd
import scipy.stats as stats

# The smallest number of Dev runs that one contingency table may hold.
#
# A one-sided Fisher's Exact test can return a small p-value from very few
# observations, because a 100% Dev failure rate is improbable by chance at any
# sample size. Four failed Dev runs against 20 passed Prod runs give
# p = 9.4e-05. That number is evidence of a small sample, not of a regression.
#
# A ratio cannot do this job. Those same 4 Dev runs against 20 Prod runs are a
# 20% sample. Only an absolute floor rejects them. The floor applies to every
# device type, with no exemption.
MIN_DEV_RUNS = 5


def analyze_dev_vs_prod(df: pd.DataFrame, alpha: float) -> list[dict]:
    """Run One-Sided Fisher's Exact tests comparing Dev vs Prod shard rates."""
    # Filter candidates: must pass at least once in prod and fail at least once
    # in dev.
    candidates = df[(df["pass_prod"] > 0) & (df["fail_dev"] > 0)]

    results = []

    for _, row in candidates.iterrows():
        pass_prod = row["pass_prod"]
        fail_prod = row["fail_prod"]
        pass_dev = row["pass_dev"]
        fail_dev = row["fail_dev"]

        # Both denominators below are >= 1: the candidate filter above requires
        # pass_prod > 0 and fail_dev > 0, and all four counts are non-negative.
        # No explicit zero-division guard is needed.
        prod_runs = pass_prod + fail_prod
        dev_runs = pass_dev + fail_dev

        device_type = row["device_type"]

        # A single failed Dev run must never produce an anomaly. See the
        # comment on MIN_DEV_RUNS for why a ratio cannot replace this floor.
        if dev_runs < MIN_DEV_RUNS:
            continue

        # One-Sided Fisher's exact test (testing if dev failure rate > prod
        # failure rate).
        _, pvalue = stats.fisher_exact(
            [[pass_prod, fail_prod], [pass_dev, fail_dev]],
            alternative="greater",
        )

        results.append(
            {
                "test_id": row["test_id"],
                "variant_hash": row["variant_hash"],
                "device_type": device_type,
                "p_value": pvalue,
                "observed_rate": fail_dev / dev_runs,
                "peer_rate": fail_prod / prod_runs,
            }
        )

    # Apply Benjamini-Hochberg FDR correction across all candidate test suites
    # to control false positive rates from multiple comparisons.
    r_df = pd.DataFrame(
        results,
        columns=[
            "test_id",
            "variant_hash",
            "device_type",
            "p_value",
            "observed_rate",
            "peer_rate",
        ],
    )
    r_df = r_df.sort_values("p_value")
    m = len(r_df)
    r_df["rank"] = np.arange(1, m + 1)
    r_df["p_adj"] = r_df["p_value"] * m / r_df["rank"]
    r_df["q_value"] = r_df["p_adj"].iloc[::-1].cummin().iloc[::-1]

    sig_skews = r_df[r_df["q_value"] <= alpha]

    # The remaining columns already match the output schema, so the significant
    # rows can be emitted directly.
    return sig_skews.drop(columns=["rank", "p_adj"]).to_dict("records")


def main(args: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Run Dev vs Prod statistical safety checks."
    )
    parser.add_argument(
        "--input-json",
        required=True,
        help="Path to input BigQuery results JSON file.",
    )
    parser.add_argument(
        "--output-json",
        required=True,
        help="Path to write output anomalies JSON file.",
    )
    parser.add_argument(
        "--alpha",
        type=float,
        default=0.05,
        help="Benjamini-Hochberg significance threshold alpha.",
    )
    parsed = parser.parse_args(args)

    with open(parsed.input_json) as f:
        data = json.load(f)

    columns = [
        "test_id",
        "variant_hash",
        "device_type",
        "pass_prod",
        "fail_prod",
        "pass_dev",
        "fail_dev",
    ]
    df = pd.DataFrame(data, columns=columns)
    anomalies = analyze_dev_vs_prod(df, parsed.alpha)

    with open(parsed.output_json, "w") as f:
        json.dump(anomalies, f, indent=2)


if __name__ == "__main__":
    main()
