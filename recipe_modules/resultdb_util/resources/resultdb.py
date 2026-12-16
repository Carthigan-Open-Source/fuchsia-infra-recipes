#!/usr/bin/env python3

# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Read JSON output from llvm-lit and upload the data to resultDB.

Usage:
  rdb [rdb flags] -- resultdb.py --json=JSON_FILE
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
from collections.abc import Iterable, Sequence
from typing import Any

BATCH_SIZE = 500
REPORT_TEST_RESULTS_PATH = "/prpc/luci.resultsink.v1.Sink/ReportTestResults"


def read_jsons(json_files: Iterable[str]) -> list[dict[str, Any]]:
    test_results = []
    for json_file in json_files:
        with open(json_file, encoding="utf-8") as f:
            data = json.load(f)
        for test in data["tests"]:
            artifact_contents = (
                test.get("artifacts", {})
                .get("artifact-content-in-request", {})
                .get("contents")
            )
            if (
                test.get("expected") and test.get("status") in ("PASS", "SKIP")
            ) or not artifact_contents:
                test.pop("artifacts", None)
                test.pop("summary_html", None)
            test_results.append(test)
    return test_results


def upload_results(
    test_results: Sequence[dict[str, Any]], address: str, auth_token: str
) -> None:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"ResultSink {auth_token}",
        "Connection": "keep-alive",
    }
    conn = http.client.HTTPConnection(address)
    try:
        for i in range(0, len(test_results), BATCH_SIZE):
            batch = test_results[i : i + BATCH_SIZE]
            conn.request(
                "POST",
                REPORT_TEST_RESULTS_PATH,
                body=json.dumps({"testResults": batch}).encode("utf-8"),
                headers=headers,
            )
            resp = conn.getresponse()
            resp_body = resp.read()
            if resp.status >= 400:
                raise RuntimeError(
                    f"ResultSink returned HTTP {resp.status} {resp.reason}: "
                    f"{resp_body.decode('utf-8', errors='replace')}"
                )
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="append", help="json output from llvm-lit")
    args = parser.parse_args()
    if not args.json:
        print("Please specify the lit json file(s).")
        return 1
    sink = None
    inv_name = ""
    if "LUCI_CONTEXT" in os.environ:
        with open(os.environ["LUCI_CONTEXT"], encoding="utf-8") as f:
            luci_ctx = json.load(f)
            sink = luci_ctx.get("result_sink")
            inv_name = (
                luci_ctx.get("resultdb", {})
                .get("current_invocation", {})
                .get("name", "")
            )
    if sink is None:
        print("result_sink not defined")
        return 1
    if inv_name.startswith("invocations/"):
        inv_id = inv_name.removeprefix("invocations/")
        print(f"ResultDB invocation: https://luci-milo.appspot.com/ui/inv/{inv_id}")
    test_results = read_jsons(args.json)
    if not test_results:
        print("Empty test results: skipping")
        return 0
    upload_results(test_results, sink["address"], sink["auth_token"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
