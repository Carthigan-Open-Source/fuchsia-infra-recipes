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
import datetime
import json
from collections.abc import Callable, Sequence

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
#
# This is not the coverage gate below. The floor bounds one contingency table.
# The coverage gate is a property of a whole device type.
MIN_DEV_RUNS = 5

# The Dev shard must run at least this share of the Prod runs of a device
# type before a comparison of that device type is meaningful.
MIN_COVERAGE_RATIO = 0.10

# Astro is exempt from the coverage ratio, for hardware scarcity. This is
# the only device name in the runner.
#
# The exemption is safe only because it is scoped to the ratio. MIN_DEV_RUNS
# still applies to Astro, so the device type with the least Dev data cannot
# turn a handful of runs into an anomaly.
COVERAGE_GATE_EXEMPT_DEVICE_TYPES = frozenset({"Astro-arm64"})

# Milo resolves a raw build id to its build page. bad_devices_runner.py builds
# its builder links the same way.
BUILD_URL_PREFIX = "https://ci.chromium.org/ui/b/"


def utc_now_isoformat() -> str:
    """Return the current UTC time as an ISO 8601 string."""
    return datetime.datetime.now(datetime.UTC).isoformat()


def device_types_with_insufficient_coverage(
    coverage: pd.DataFrame,
) -> dict[str, str]:
    """Implement the coverage gate.

    The coverage gate decides whether the Dev shard runs a device type often
    enough for the comparison to be meaningful. A device type fails the gate
    when its Dev runs are less than MIN_COVERAGE_RATIO of its Prod runs.

    Return a dict that maps each device type that fails the gate to the
    reason. A device type that passes the gate is not in the dict.

    The ratio uses all runs of a device type, not the runs of one test. The
    reason is that a device type can run most of its tests in Dev, but run
    each one rarely. For example, over seven days, 80% of the QEMU-riscv64
    test groups that run in Prod also ran in Dev, but Dev had only 3.2% of
    the Prod runs. A per-test ratio could admit some of these tests, because
    one test can have a high ratio even when its device type has too little
    Dev data. The per-device-type ratio rejects all of them.

    coverage_agg guarantees prod_runs > 0, so this needs no zero guard.
    """
    return {
        row["device_type"]: f"under {MIN_COVERAGE_RATIO:.0%}"
        for _, row in coverage.iterrows()
        if row["device_type"] not in COVERAGE_GATE_EXEMPT_DEVICE_TYPES
        and row["dev_runs"] / row["prod_runs"] < MIN_COVERAGE_RATIO
    }


def analyze_dev_vs_prod(
    df: pd.DataFrame,
    coverage: pd.DataFrame,
    alpha: float,
    detected_timestamp: str,
) -> list[dict]:
    """Run One-Sided Fisher's Exact tests comparing Dev vs Prod shard rates.

    Every anomaly gets detected_timestamp, so every row of one run shares it.
    The destination table needs it, and the PLX alert selects the recent rows
    with it. The recipe must not overwrite this value.
    """
    # Filter candidates: must pass at least once in prod and fail at least once
    # in dev.
    candidates = df[(df["pass_prod"] > 0) & (df["fail_dev"] > 0)]

    # Drop the device types that the Dev shard does not sample enough of. This
    # must happen before the Benjamini-Hochberg step below, which divides alpha
    # by the number of rows that remain. A row that can never be reported must
    # not make the threshold harsher for the rows that can.
    excluded = device_types_with_insufficient_coverage(coverage)
    candidates = candidates[~candidates["device_type"].isin(list(excluded))]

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
                # One example of each side, so a reader can open the Dev
                # failure and a green Prod run of the same test. The query
                # guarantees both for a candidate row.
                "latest_failed_dev_build_id": row["latest_failed_dev_build_id"],
                "latest_passed_prod_build_id": row["latest_passed_prod_build_id"],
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
            "latest_failed_dev_build_id",
            "latest_passed_prod_build_id",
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
    anomalies = sig_skews.drop(columns=["rank", "p_adj"]).to_dict("records")
    for anomaly in anomalies:
        anomaly["detected_timestamp"] = detected_timestamp
    return anomalies


def format_summary_html(anomalies: list[dict]) -> str:
    """Format detected Dev vs Prod regressions as an HTML summary table."""
    if not anomalies:
        return "No statistically significant Dev vs Prod regressions detected."

    html_parts = [
        f"<h4>Dev vs Prod Statistically Significant Regressions ({len(anomalies)})</h4>",
        "<table border='1' cellpadding='4' cellspacing='0' style='border-collapse: collapse;'>",
        "<tr>"
        "<th>Device Type</th>"
        "<th>Test ID</th>"
        "<th>Variant Hash</th>"
        "<th>Dev Fail Rate</th>"
        "<th>Prod Fail Rate</th>"
        "<th>FDR q-value</th>"
        "<th>Evidence</th>"
        "</tr>",
    ]
    for a in anomalies:
        # A reported row turns this builder red, and a red build blocks the
        # push from Dev to Prod. So the person who sees the red build must
        # decide if each row is a real regression. These two links are the
        # evidence: the Dev build shows the failure, and the Prod build shows
        # the same test passing. The query guarantees both ids on a reported
        # row, so neither link needs a guard.
        dev_url = f"{BUILD_URL_PREFIX}{a['latest_failed_dev_build_id']}"
        prod_url = f"{BUILD_URL_PREFIX}{a['latest_passed_prod_build_id']}"
        html_parts.append(
            "<tr>"
            f"<td>{a['device_type']}</td>"
            f"<td><code>{a['test_id']}</code></td>"
            f"<td><code>{a['variant_hash']}</code></td>"
            f"<td>{a['observed_rate']:.1%}</td>"
            f"<td>{a['peer_rate']:.2%}</td>"
            f"<td>{a['q_value']:.4f}</td>"
            f"<td><a href='{dev_url}' target='_blank'>dev fail</a>"
            f" | <a href='{prod_url}' target='_blank'>prod pass</a></td>"
            "</tr>"
        )
    html_parts.append("</table>")
    # Do not put newlines between the parts. Milo converts each newline in
    # step_text to a <br/>. A <br/> is not legal between </tr> and <tr>, so the
    # HTML parser would move every <br/> out in front of the table, and a table
    # of 14 device types would print 16 blank lines above itself.
    return "".join(html_parts)


def format_coverage_html(coverage: pd.DataFrame) -> str:
    """Report the Dev shard coverage, and the gate verdict, per device type.

    Without this table a reader cannot tell the difference between "the Dev
    shard is safe" and "the check had no Dev data". The verdict column also
    makes the coverage gate visible. A device type that leaves the
    comparison must not leave it silently.

    Both ratios are shown. Run coverage drives the gate. Group coverage is the
    share of test groups that run in Prod and also run in Dev. It tells a
    narrow shard from a shallow one: a device type can run most of its test
    groups in Dev, and still fail the gate, because it runs each one rarely.
    """
    if coverage.empty:
        return ""

    rows = coverage.sort_values("prod_runs", ascending=False)
    total_prod_runs = int(rows["prod_runs"].sum())
    total_dev_runs = int(rows["dev_runs"].sum())
    excluded = device_types_with_insufficient_coverage(coverage)

    html_parts = [
        "<h4>Dev shard coverage of the Prod workload "
        f"({total_dev_runs / total_prod_runs:.1%})</h4>",
        "<p>This check can only compare a device type whose Dev shard runs at "
        f"least {MIN_COVERAGE_RATIO:.0%} of its Prod runs.</p>",
        "<table border='1' cellpadding='4' cellspacing='0' "
        "style='border-collapse: collapse;'>",
        "<tr>"
        "<th>Device Type</th>"
        "<th>Prod Runs</th>"
        "<th>Dev Runs</th>"
        "<th>Run Coverage</th>"
        "<th>Prod Test Groups</th>"
        "<th>Also Run in Dev</th>"
        "<th>In Comparison?</th>"
        "</tr>",
    ]
    for _, row in rows.iterrows():
        device_type = row["device_type"]
        prod_runs = int(row["prod_runs"])
        dev_runs = int(row["dev_runs"])
        prod_groups = int(row["prod_groups"])
        covered = int(row["covered_groups"])

        reason = excluded.get(device_type)
        if device_type in COVERAGE_GATE_EXEMPT_DEVICE_TYPES:
            verdict = "yes (exempt, limited hardware)"
        elif reason:
            verdict = f"no ({reason})"
        else:
            verdict = "yes"

        html_parts.append(
            "<tr>"
            f"<td>{device_type}</td>"
            f"<td>{prod_runs}</td>"
            f"<td>{dev_runs}</td>"
            f"<td>{dev_runs / prod_runs:.1%}</td>"
            f"<td>{prod_groups}</td>"
            f"<td>{covered}</td>"
            f"<td>{verdict}</td>"
            "</tr>"
        )
    html_parts.append("</table>")
    # See format_summary_html for why the parts carry no newline. The one
    # newline below sits outside both tables, so it is a single wanted break
    # between the anomaly section and this one.
    return "\n" + "".join(html_parts)


def main(
    args: Sequence[str] | None = None,
    now: Callable[[], str] = utc_now_isoformat,
) -> None:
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
        help="Path to write output results JSON file.",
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
        "row_kind",
        "test_id",
        "variant_hash",
        "device_type",
        "pass_prod",
        "fail_prod",
        "pass_dev",
        "fail_dev",
        "prod_groups",
        "covered_groups",
        "prod_runs",
        "dev_runs",
        "latest_failed_dev_build_id",
        "latest_passed_prod_build_id",
    ]
    df = pd.DataFrame(data, columns=columns)

    # The query returns two kinds of row in one result, to keep the cost of a
    # single scan. The query is a resource of this recipe, so it always ships
    # at the same version as this script, and an unknown row_kind is a bug.
    # Reading such a row as a DETAIL row would drop every coverage row and
    # switch the coverage gate off without a word.
    # This is sorted because the order in which a set prints is not stable
    # across runs, and the unit test asserts this message. This uses str() to
    # cast each kind because a row that omits row_kind gives NaN, and sorting
    # a NaN next to a string raises.
    unexpected = sorted(
        str(kind) for kind in set(df["row_kind"].unique()) - {"DETAIL", "COVERAGE"}
    )
    assert not unexpected, f"unexpected row_kind: {unexpected}"

    is_coverage = df["row_kind"] == "COVERAGE"
    detail = df[~is_coverage]
    coverage = df[is_coverage]

    anomalies = analyze_dev_vs_prod(detail, coverage, parsed.alpha, now())
    output = {
        "anomalies": anomalies,
        "summary_html": format_summary_html(anomalies) + format_coverage_html(coverage),
    }

    with open(parsed.output_json, "w") as f:
        json.dump(output, f, indent=2)


if __name__ == "__main__":
    main()
