#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Statistical engine for detecting persistent hardware bot outliers.

This module implements a two-stage statistical anomaly detection pipeline:
1. Bayesian Online Changepoint Detection (BOCD) over daily test outcomes to
   identify the most recent stable window of performance.
2. Two-dimensional Chi-Squared contingency table analysis with Benjamini-
   Hochberg False Discovery Rate (FDR) control to identify bots whose failure
   rates significantly exceed their peer baseline.

References:
- Design Document:
  https://docs.google.com/document/d/1xu9mt2wJB9cGfr38C3tAIZUQDBZ7vElPkAjCn3OXqFE/edit
- Adams & MacKay (2007), "Bayesian Online Changepoint Detection":
  https://arxiv.org/abs/0710.3742
- BOCD with Coin Tosses Walkthrough:
  https://grdm.io/posts/bocd-coin-tosses/
"""

from __future__ import annotations

import argparse
import datetime
import json
import urllib.parse
from collections.abc import Sequence

import numpy as np
import pandas as pd
import scipy.stats as stats


class BetaBinomialBOCD:
    """Bayesian Online Changepoint Detection with a Beta-Binomial conjugate model.

    Implements online Bayesian changepoint inference (Adams & MacKay, 2007) over
    daily test execution outcomes (successes / failures). Calculates posterior
    probability mass over candidate run-lengths (days since the most recent
    failure-rate shift) to dynamically crop older history before evaluating
    current peer group statistics.
    """

    def __init__(
        self,
        prior_pass_count: float,
        prior_fail_count: float,
        p_transition: float,
    ) -> None:
        """Initialize BOCD prior hyperparameters.

        Args:
            prior_pass_count: Pseudo-success count for baseline Beta prior (e.g.
              98.0 for a 98% pass baseline).
            prior_fail_count: Pseudo-failure count for baseline Beta prior (e.g.
              2.0 for a 2% fail baseline).
            p_transition: Prior probability that the failure rate changes from
              one 24-hour interval to the next (hazard rate).
        """
        self._prior_pass_count = prior_pass_count
        self._prior_fail_count = prior_fail_count
        self._p_transition = p_transition
        # Initial belief before observations: run length r=0 has probability 1.0.
        self._run_length_dist = np.array([1.0])
        self._alphas = np.array([prior_pass_count])
        self._betas = np.array([prior_fail_count])

    def update(self, successes: int, total: int) -> float:
        """Incorporate a single day's test outcomes and update run-length probabilities.

        Args:
            successes: Number of passing tasks observed on this day.
            total: Total number of tasks observed on this day.

        Returns:
            The changepoint posterior probability mass at run-length r=0 (probability
            that a new statistical regime started on this observation day).
        """
        failures = total - successes

        # Compute predictive probability of observing (successes, total) under
        # each active run-length model.
        pred_probs = stats.betabinom.pmf(successes, total, self._alphas, self._betas)
        # Protect against numerical floating-point underflow to exact 0.0.
        # Note: Another possibility here would be to switch to using log-probabilities instead.
        pred_probs = np.maximum(pred_probs, 1e-300)

        # Growth probability: run length increases by 1 without a regime transition.
        growth = self._run_length_dist * pred_probs * (1.0 - self._p_transition)
        # Changepoint probability: transition occurs and run length drops to 0.
        cp_prob = np.sum(self._run_length_dist * pred_probs * self._p_transition)

        new_r = np.append(cp_prob, growth)
        # Normalize probability distribution over all valid run-lengths [0 .. t].
        sum_r = np.sum(new_r)
        assert sum_r > 0, (
            "BOCD run length probability mass sum must be strictly positive"
        )
        self._run_length_dist = new_r / sum_r

        # Update Beta parameters:
        # r=0 corresponds to a new regime entering the next step with zero
        # observations (pure prior).
        # r>0 increments existing accumulated counts with today's observation.
        self._alphas = np.append([self._prior_pass_count], self._alphas + successes)
        self._betas = np.append([self._prior_fail_count], self._betas + failures)
        return float(cp_prob)


def run_forward_bocd(bot_group_sorted: pd.DataFrame) -> int:
    """Run BOCD forward across chronological daily rows and return the most probable active run length."""
    detector = BetaBinomialBOCD(
        prior_pass_count=98.0,
        prior_fail_count=2.0,
        p_transition=1.0 / 30.0,
    )
    for _, row in bot_group_sorted.iterrows():
        detector.update(row["passes"], row["total_tasks"])
    r_max = np.argmax(detector._run_length_dist)
    # A run length of r=0 (changepoint on the latest day) corresponds to a 1-day
    # window (today only). A run length of r>=1 corresponds to an r-day window.
    return max(int(r_max), 1)


def compute_pearson_residual(
    observed_fails: int,
    expected_fails: float,
    row_total: int,
    col_total_fails: int,
    grand_total: int,
) -> float:
    """Compute standardized Pearson residual Z-score for an observed cell."""
    if grand_total <= 0 or expected_fails <= 0:
        return 0.0

    p_row = row_total / grand_total
    p_col = col_total_fails / grand_total

    denom_sq = expected_fails * (1.0 - p_row) * (1.0 - p_col)
    if denom_sq <= 0:
        return 0.0
    return float((observed_fails - expected_fails) / np.sqrt(denom_sq))


def _get_latest_id(slice_df: pd.DataFrame, field_name: str) -> str:
    """Get the most recent failed build/task ID across the days covered."""
    items = [item for item in slice_df[field_name] if pd.notna(item) and item != ""]
    return str(items[-1]) if items else ""


def run_pipeline(df: pd.DataFrame, alpha: float) -> list[dict]:
    """Execute the Forward BOCD + Peer Chi-Squared/Fisher anomaly detection pipeline."""
    group_results = []

    # For each test/variant, find bots whose behaviour on that test deviates significantly from the peer norm.
    for (test_id, variant_hash), group in df.groupby(["test_id", "variant_hash"]):
        n_bots = len(group["bot_id"].unique())
        if n_bots < 2:
            continue

        bot_stable_data = {}

        for bot_id, bot_group in group.groupby("bot_id"):
            bot_group_sorted = bot_group.sort_values("run_date").copy()
            r_max = run_forward_bocd(bot_group_sorted)
            stable_slice = bot_group_sorted.iloc[-r_max:]

            # In LUCI, variant_hash is a deterministic hash of variant dimensions,
            # so all rows with the same variant_hash share identical builder and environment.
            last_row = bot_group_sorted.iloc[-1]
            passes = stable_slice["passes"].sum()
            failures = stable_slice["failures"].sum()
            total_runs = passes + failures
            # A bot is considered "RECOVERING" if its most recent active day had 0 failures,
            # indicating that recent tests are passing while the historical changepoint window
            # still contains failures from the earlier outage.
            recent_fails = last_row["failures"]
            status = "RECOVERING" if recent_fails == 0 else "FAILING"

            latest_task_id = _get_latest_id(stable_slice, "latest_failed_task_id")
            latest_build_id = _get_latest_id(stable_slice, "latest_failed_build_id")

            bot_stable_data[bot_id] = {
                "passes": passes,
                "failures": failures,
                "total": total_runs,
                "project": last_row["project"],
                "builder": last_row["builder"],
                "test_environment": last_row["test_environment"],
                "stable_window_days": r_max,
                "status": status,
                "latest_failed_task_id": latest_task_id,
                "latest_failed_build_id": latest_build_id,
            }

        # We need at least two active bots to perform a peer comparison.
        bot_ids = list(bot_stable_data.keys())
        if len(bot_ids) < 2:
            continue

        table = np.array(
            [
                [bot_stable_data[bid]["passes"], bot_stable_data[bid]["failures"]]
                for bid in bot_ids
            ]
        )

        # If all compared devices had 100% success or 100% failure, or if any marginal sum is 0,
        # there is zero variance across peers.
        if np.any(table.sum(axis=0) == 0) or np.any(table.sum(axis=1) == 0):
            continue

        try:
            if len(bot_ids) == 2:
                # Use Fisher's exact test for 2x2 contingency tables.
                _, p_val = stats.fisher_exact(table)
            else:
                _, p_val, _, _ = stats.chi2_contingency(table, correction=False)
        except ValueError:
            continue

        # Expected cell frequencies under row/column independence:
        row_sums = table.sum(axis=1)
        col_sums = table.sum(axis=0)
        total = table.sum()
        assert total > 0
        expected = np.outer(row_sums, col_sums) / total

        group_results.append(
            {
                "test_id": test_id,
                "variant_hash": variant_hash,
                "p_value": p_val,
                "bot_ids": bot_ids,
                "table": table,
                "expected": expected,
                "bot_stable_data": bot_stable_data,
            }
        )

    # Step 1: Apply Benjamini-Hochberg FDR correction across all test-variant groups
    # to control false positive rates from multiple comparisons.
    # Reference: https://en.wikipedia.org/wiki/False_discovery_rate#Benjamini%E2%80%93Hochberg_procedure
    g_df = pd.DataFrame(
        group_results,
        columns=[
            "test_id",
            "variant_hash",
            "p_value",
            "bot_ids",
            "table",
            "expected",
            "bot_stable_data",
        ],
    )
    g_df = g_df.sort_values("p_value")
    m = len(g_df)
    g_df["rank"] = np.arange(1, m + 1)
    g_df["p_adj"] = g_df["p_value"] * m / g_df["rank"]
    g_df["q_value"] = g_df["p_adj"].iloc[::-1].cummin().iloc[::-1]

    sig_groups = g_df[g_df["q_value"] <= alpha]

    # Step 2: For tests identified as having divergent behaviour across bots,
    # evaluate individual bot standardized residuals to isolate which specific bots
    # are experiencing elevated failure rates.
    anomalies = []
    detected_timestamp = datetime.datetime.now(datetime.UTC).isoformat()

    for _, row in sig_groups.iterrows():
        bot_ids = row["bot_ids"]
        table = row["table"]
        expected = row["expected"]
        q_val = row["q_value"]
        bot_stable_data = row["bot_stable_data"]

        grand_total = np.sum(table)
        col_total_fails = np.sum(table[:, 1])

        for i, bot_id in enumerate(bot_ids):
            observed_fails = table[i, 1]
            expected_fails = expected[i, 1]
            row_total = table[i, 0] + table[i, 1]

            residual = compute_pearson_residual(
                observed_fails,
                expected_fails,
                row_total,
                col_total_fails,
                grand_total,
            )

            # Standardized Pearson residuals asymptotically follow N(0, 1) (Haberman, 1973:
            # https://www.jstor.org/stable/2529686). Z = +1.96 corresponds to a two-tailed
            # 95% confidence critical threshold (https://en.wikipedia.org/wiki/1.96).
            if residual > 1.96:
                bot_info = bot_stable_data[bot_id]
                anomalies.append(
                    {
                        "bot_id": bot_id,
                        "test_id": row["test_id"],
                        "variant_hash": row["variant_hash"],
                        "test_environment": bot_info["test_environment"],
                        "builder": bot_info["builder"],
                        "project": bot_info["project"],
                        "observed_rate": bot_info["failures"] / bot_info["total"],
                        "peer_rate": expected_fails / bot_info["total"],
                        "statistical_residual": residual,
                        "q_value": q_val,
                        "stable_window_days": bot_info["stable_window_days"],
                        "latest_failed_task_id": bot_info["latest_failed_task_id"],
                        "latest_failed_build_id": bot_info["latest_failed_build_id"],
                        "status": bot_info["status"],
                        "detected_timestamp": detected_timestamp,
                    }
                )

    return anomalies


def group_by(seq, key):
    """Group items in sequence by key function."""
    groups = {}
    for item in seq:
        groups.setdefault(key(item), []).append(item)
    return groups


def summarize_bots(anomalies: list[dict]) -> list[dict]:
    """Group anomalies by bot_id and compute summary metrics."""
    by_bot_id = group_by(anomalies, lambda a: a["bot_id"])
    unique_bots = []
    for bot_id, group in by_bot_id.items():
        failing_group = [a for a in group if a["status"] == "FAILING"]
        target_group = failing_group or group
        status = "FAILING" if failing_group else "RECOVERING"
        # For failing bots, pick the worst actively failing anomaly.
        # For recovering bots, pick the worst anomaly in the group.
        worst_anomaly = max(
            target_group,
            key=lambda a: a["statistical_residual"],
        )
        unique_bots.append(
            {
                "bot_id": bot_id,
                "test_environment": worst_anomaly["test_environment"],
                "builder": worst_anomaly["builder"],
                "anomaly_count": len(target_group),
                "max_residual": worst_anomaly["statistical_residual"],
                "worst_fail_rate": worst_anomaly["observed_rate"],
                "peer_rate": worst_anomaly["peer_rate"],
                "worst_test": worst_anomaly["test_id"],
                "status": status,
            }
        )
    # Sort bots by highest Z-score descending, with deterministic tie-breaking.
    return sorted(
        unique_bots,
        key=lambda b: (-b["max_residual"], -b["worst_fail_rate"], b["bot_id"]),
    )


def format_summary_html(unique_bots: list[dict], anomalies: list[dict]) -> str:
    """Generate HTML presentation tables for unique bots and test anomalies."""
    if not anomalies:
        return "No persistent bot outliers detected."

    # Filter out recovering bots from the Milo UI presentation so oncallers
    # focus exclusively on active failures.
    active_bots = [b for b in unique_bots if b["status"] == "FAILING"]
    recovering_count = len(unique_bots) - len(active_bots)

    if not active_bots:
        return (
            f"No active failing bot outliers detected ({recovering_count} recovering bot(s) monitored).<br/>"
            "<i>Complete raw records remain available in <b>'anomalies.json'</b> and <b>'unique_bots_summary.json'</b> logs.</i>"
        )

    active_bot_ids = {b["bot_id"] for b in active_bots}
    # Only display active failing test anomalies for active bots
    active_anomalies = [
        a
        for a in anomalies
        if a["bot_id"] in active_bot_ids and a["status"] == "FAILING"
    ]

    # Map each active bot to its rank order (most significant Z-score first).
    # All active_anomalies are guaranteed to have a bot_id in active_bots, so
    # direct indexing bot_rank[a["bot_id"]] asserts schema invariants.
    bot_rank = {b["bot_id"]: idx for idx, b in enumerate(active_bots)}
    sorted_anomalies = sorted(
        active_anomalies,
        key=lambda a: (
            bot_rank[a["bot_id"]],
            -a["statistical_residual"],
            a["test_id"],
        ),
    )

    notes = [
        "  <b>Report Notes:</b><br/>",
        "  • <b>Sorting</b>: Ranked by <b>Z-Score (Standardized Residual) descending</b> so the most statistically significant outliers appear at the top.<br/>",
    ]
    if recovering_count > 0:
        notes.append(
            f"  • <b>Filtered Recovering Bots</b>: Hidden {recovering_count} recovering bot(s) "
            "(zero failures on their latest active execution day) to keep oncall focus on active failures. "
            "Complete records remain in <b>'anomalies.json'</b>.<br/>"
        )
    notes.extend(
        [
            "  • <b>Days Since Changepoint</b>: The number of active execution days evaluated since the bot's most recent changepoint up to today.<br/>",
            "  • <i>Complete raw data available in <b>'anomalies.json'</b> and <b>'unique_bots_summary.json'</b> logs.</i>",
        ]
    )

    lines = [
        "<br/><div style='background-color: #f8f9fa; border: 1px solid #d1d5db; border-radius: 4px; padding: 10px 14px; margin-bottom: 14px; font-family: sans-serif; font-size: 12px; line-height: 1.6;'>",
        *notes,
        "</div>",
        f"<h3>Table 1: Active Failing Bots Summary ({len(active_bots)} Bots)</h3>",
        "<table border='1' cellpadding='4' style='border-collapse: collapse; font-family: monospace; font-size: 12px;'>",
        "  <tr style='background-color: #f2f2f2;'>",
        "    <th>Bot ID</th>",
        "    <th>Environment</th>",
        "    <th>Flagged Tests</th>",
        "    <th>Bot Fail Rate</th>",
        "    <th>Peer Fail Rate</th>",
        "    <th>Max Z-Score</th>",
        "  </tr>",
    ]
    for b in active_bots:
        bot_id = b["bot_id"]
        swarming_url = f"https://chrome-swarming.appspot.com/bot?id={bot_id}"
        lines.append(
            f"  <tr>"
            f"    <td><a href='{swarming_url}' target='_blank'><b>{bot_id}</b></a></td>"
            f"    <td>{b['test_environment']}</td>"
            f"    <td align='center'>{b['anomaly_count']}</td>"
            f"    <td align='right' style='color: red;'><b>{b['worst_fail_rate']:.1%}</b></td>"
            f"    <td align='right'>{b['peer_rate']:.1%}</td>"
            f"    <td align='right'>+{b['max_residual']:.2f}</td>"
            f"  </tr>"
        )
    lines.append("</table><br/>")

    lines.extend(
        [
            f"<h3>Table 2: Active Outlier Test Anomalies ({len(sorted_anomalies)} Test Anomalies)</h3>",
            "<table border='1' cellpadding='4' style='border-collapse: collapse; font-family: monospace; font-size: 11px;'>",
            "  <tr style='background-color: #f2f2f2;'>",
            "    <th>Bot ID</th>",
            "    <th>Environment</th>",
            "    <th>Test Name</th>",
            "    <th>Builder</th>",
            "    <th>Fail Rate</th>",
            "    <th>Peer Rate</th>",
            "    <th>Z-Score</th>",
            "    <th>q-Value</th>",
            "    <th>Days Since Changepoint</th>",
            "  </tr>",
        ]
    )
    for a in sorted_anomalies:
        bot_id = a["bot_id"]
        test_id = a["test_id"]
        builder = a["builder"]
        task_id = a["latest_failed_task_id"]
        build_id = a["latest_failed_build_id"]
        project = a["project"]

        swarming_bot_url = f"https://chrome-swarming.appspot.com/bot?id={bot_id}"

        if task_id:
            test_url = f"https://chrome-swarming.appspot.com/task?id={task_id}"
        else:
            encoded_test_id = urllib.parse.quote(test_id, safe="")
            test_url = f"https://ci.chromium.org/ui/test/{project}/{encoded_test_id}"

        if build_id:
            builder_url = f"https://ci.chromium.org/ui/b/{build_id}"
            builder_html = f"<a href='{builder_url}' target='_blank'>{builder}</a>"
        else:
            builder_html = builder

        lines.append(
            f"  <tr>"
            f"    <td><a href='{swarming_bot_url}' target='_blank'><b>{bot_id}</b></a></td>"
            f"    <td>{a['test_environment']}</td>"
            f"    <td style='max-width: 400px; word-break: break-all;'><a href='{test_url}' target='_blank'>{test_id}</a></td>"
            f"    <td>{builder_html}</td>"
            f"    <td align='right' style='color: red;'><b>{a['observed_rate']:.1%}</b></td>"
            f"    <td align='right'>{a['peer_rate']:.1%}</td>"
            f"    <td align='right'>+{a['statistical_residual']:.2f}</td>"
            f"    <td align='right'>{a['q_value']:.4f}</td>"
            f"    <td align='center'>{a['stable_window_days']}d</td>"
            f"  </tr>"
        )
    lines.append("</table><br/>")
    return "".join(lines)


COLUMNS = [
    "bot_id",
    "test_id",
    "variant_hash",
    "project",
    "builder",
    "test_environment",
    "run_date",
    "passes",
    "failures",
    "total_tasks",
    "latest_failed_task_id",
    "latest_failed_build_id",
]


def main(args: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run Bad Devices Anomaly Detection.")
    parser.add_argument(
        "--input-json", required=True, help="Path to input BigQuery results JSON file."
    )
    parser.add_argument(
        "--output-json", required=True, help="Path to write output results JSON file."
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

    df = pd.DataFrame(data, columns=COLUMNS)
    anomalies = run_pipeline(df, parsed.alpha)
    unique_bots = summarize_bots(anomalies)
    summary_html = format_summary_html(unique_bots, anomalies)

    results = {
        "anomalies": anomalies,
        "unique_bots": unique_bots,
        "summary_html": summary_html,
    }

    with open(parsed.output_json, "w") as f:
        json.dump(results, f, indent=2)


if __name__ == "__main__":
    main()
