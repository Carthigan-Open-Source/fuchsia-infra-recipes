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
   rates significantly exceed their peer baseline. Each bot is compared with
   its peers' runs on the same dates as the bot's stable window.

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

# Minimum thresholds to avoid flagging one-off flakes or tiny failure-rate diffs.
MIN_WINDOW_FAILURES = 2
MIN_EFFECT_DIFF = 0.05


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


def same_date_peer_counts(
    peer_rows: pd.DataFrame, bot_id: str, window_start: str
) -> tuple[int, int]:
    """Sum the peers' passes and failures on the dates of a bot's stable window.

    Each bot has its own BOCD window. Comparing a bot's window with its peers'
    own windows mixes time periods: if a test breaks on every bot, a bot whose
    window starts at the break looks worse than peers whose windows still hold
    passes from before the break. Comparing on the same dates avoids this.
    """
    peers = peer_rows[
        (peer_rows["bot_id"].isna() | (peer_rows["bot_id"] != bot_id))
        & (peer_rows["run_date"] >= window_start)
    ]
    return int(peers["passes"].sum()), int(peers["failures"].sum())


def _compute_bot_stable_data(group: pd.DataFrame) -> dict[str, dict]:
    """Run Forward BOCD on each bot in a test/variant group to get stable window stats."""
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
        # A bot is considered "RECOVERING" if its most recent active day had 0 failures,
        # indicating that recent tests are passing while the historical changepoint window
        # still contains failures from the earlier outage.
        status = "RECOVERING" if last_row["failures"] == 0 else "FAILING"

        bot_stable_data[bot_id] = {
            "passes": passes,
            "failures": failures,
            "total": passes + failures,
            "project": last_row["project"],
            "builder": last_row["builder"],
            "test_environment": last_row["test_environment"],
            "stable_window_days": r_max,
            "window_start": stable_slice["run_date"].iloc[0],
            "status": status,
            "latest_failed_task_id": _get_latest_id(
                stable_slice, "latest_failed_task_id"
            ),
            "latest_failed_build_id": _get_latest_id(
                stable_slice, "latest_failed_build_id"
            ),
        }
    return bot_stable_data


def _evaluate_test_group(
    test_id: str,
    variant_hash: str,
    group: pd.DataFrame,
    pool: pd.DataFrame,
) -> dict | None:
    """Run Step 1 Fisher/Chi-squared homogeneity test for one test/variant group."""
    if len(group["bot_id"].unique()) < 2:
        return None

    bot_stable_data = _compute_bot_stable_data(group)
    # We need at least two active bots to perform a peer comparison.
    bot_ids = list(bot_stable_data.keys())
    if len(bot_ids) < 2:
        return None

    table = np.array(
        [
            [bot_stable_data[bid]["passes"], bot_stable_data[bid]["failures"]]
            for bid in bot_ids
        ]
    )
    # If all compared devices had 100% success or 100% failure, or if any marginal sum is 0,
    # there is zero variance across peers.
    if np.any(table.sum(axis=0) == 0) or np.any(table.sum(axis=1) == 0):
        return None

    try:
        if len(bot_ids) == 2:
            # Use Fisher's exact test for 2x2 contingency tables.
            _, p_val = stats.fisher_exact(table)
        else:
            _, p_val, _, _ = stats.chi2_contingency(table, correction=False)
    except ValueError:
        return None

    # Dated runs that Step 2 can restrict to a bot's window: daily rows of
    # bots with failures, plus the daily healthy pool.
    peer_rows = pd.concat([group[group["run_date"].notna()], pool])
    return {
        "test_id": test_id,
        "variant_hash": variant_hash,
        "p_value": p_val,
        "bot_stable_data": bot_stable_data,
        "peer_rows": peer_rows,
    }


def _apply_fdr_correction(group_results: list[dict], alpha: float) -> pd.DataFrame:
    """Apply Benjamini-Hochberg FDR correction and return significant test groups.

    Reference: https://en.wikipedia.org/wiki/False_discovery_rate#Benjamini%E2%80%93Hochberg_procedure
    """
    g_df = pd.DataFrame(
        group_results,
        columns=[
            "test_id",
            "variant_hash",
            "p_value",
            "bot_stable_data",
            "peer_rows",
        ],
    ).sort_values("p_value")
    m = len(g_df)
    g_df["rank"] = np.arange(1, m + 1)
    g_df["p_adj"] = g_df["p_value"] * m / g_df["rank"]
    g_df["q_value"] = g_df["p_adj"].iloc[::-1].cummin().iloc[::-1]
    return g_df[g_df["q_value"] <= alpha]


def _passes_anomaly_gates(
    observed_fails: int,
    observed_rate: float,
    peer_rate: float,
) -> bool:
    """Return True if a bot has enough failures and a large enough rate gap."""
    return (
        observed_fails >= MIN_WINDOW_FAILURES
        and (observed_rate - peer_rate) >= MIN_EFFECT_DIFF
    )


def _find_group_anomalies(row: pd.Series, detected_timestamp: str) -> list[dict]:
    """Run Step 2 standardized Pearson residual checks for one significant group."""
    anomalies = []
    q_val = row["q_value"]
    for bot_id, bot_info in row["bot_stable_data"].items():
        observed_fails = bot_info["failures"]
        # A bot with fewer than MIN_WINDOW_FAILURES failures in its window
        # (including 0-failure bots and single one-off flakes) is not flagged.
        if observed_fails < MIN_WINDOW_FAILURES:
            continue

        peer_passes, peer_fails = same_date_peer_counts(
            row["peer_rows"], bot_id, bot_info["window_start"]
        )
        row_total = bot_info["total"]
        col_total_fails = observed_fails + peer_fails
        grand_total = row_total + peer_passes + peer_fails
        expected_fails = row_total * col_total_fails / grand_total

        observed_rate = observed_fails / row_total
        peer_rate = expected_fails / row_total
        if not _passes_anomaly_gates(observed_fails, observed_rate, peer_rate):
            continue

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
            anomalies.append(
                {
                    "bot_id": bot_id,
                    "test_id": row["test_id"],
                    "variant_hash": row["variant_hash"],
                    "test_environment": bot_info["test_environment"],
                    "builder": bot_info["builder"],
                    "project": bot_info["project"],
                    "observed_rate": observed_rate,
                    "peer_rate": peer_rate,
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


def run_pipeline(df: pd.DataFrame, alpha: float) -> list[dict]:
    """Execute the Forward BOCD + Peer Chi-Squared/Fisher anomaly detection pipeline."""
    # Rows without a bot_id are the "healthy pool": for each test, variant and
    # day, the summed runs of all bots with 0 failures in the lookback window
    # (see query_bad_devices.sql). They are only used as same-date peers in
    # Step 2. Those bots also have one undated 30-day summary row each, which
    # Step 1 uses.
    is_pool = df["bot_id"].isna()
    # iter() is needed: dict() on a GroupBy would use its keys attribute.
    pool_by_test = dict(iter(df[is_pool].groupby(["test_id", "variant_hash"])))
    df = df[~is_pool]

    # Step 1: Identify test/variant groups with divergent behaviour across bots.
    group_results = []
    for (test_id, variant_hash), group in df.groupby(["test_id", "variant_hash"]):
        pool = pool_by_test.get((test_id, variant_hash), group.iloc[:0])
        result = _evaluate_test_group(test_id, variant_hash, group, pool)
        if result is not None:
            group_results.append(result)

    sig_groups = _apply_fdr_correction(group_results, alpha)

    # Step 2: Evaluate individual bot standardized residuals within significant groups.
    anomalies = []
    detected_timestamp = datetime.datetime.now(datetime.UTC).isoformat()
    for _, row in sig_groups.iterrows():
        anomalies.extend(_find_group_anomalies(row, detected_timestamp))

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
