# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from collections.abc import Iterable, Sequence
from typing import Any


def upload_results(test_result: dict[str, Any], url: str, auth_token: str) -> None:
    req = urllib.request.Request(
        url,
        data=json.dumps({"test_results": [test_result]}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"ResultSink {auth_token}",
        },
    )
    urllib.request.urlopen(req)


def add_artifacts_to_test_result(
    test_result: dict[str, Any], artifacts: Iterable[Sequence[str]]
) -> None:
    """
    Args:
        test_result (dict(str, str)): A dictionary containing the json test_results.

        artifacts (list(list(str, str))): a list containing tuples of size 2 where
            the first element of the tuple is the name of the artifact, and the
            second is the file path to the artifact.
    """
    if not test_result.get("artifacts") and artifacts:
        test_result["artifacts"] = {}

    for name, path in artifacts:
        test_result["artifacts"][name] = {"filePath": path}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Uploads the test result to resultdb. The input is expected to be \
        a json conforming to a TestResult proto message"
    )

    parser.add_argument(
        "test_result",
        action="store",
        help="json string to upload to ResultDB",
    )

    parser.add_argument(
        "--artifact",
        dest="artifacts",
        nargs=2,
        action="append",
        default=[],
        help="artifact to upload as part of the test result, the first arg \
        is the name of the artifact and the second is the path to the artifact, \
        it can be repeated, \
        e.g. --artifact foo path/to/foo --artifact bar path/to/bar",
    )

    args = parser.parse_args()

    sink = None
    if "LUCI_CONTEXT" in os.environ:
        with open(os.environ["LUCI_CONTEXT"], encoding="utf-8") as f:
            sink = json.load(f)["result_sink"]
    if sink is None:
        print("result_sink not defined in LUCI_CONTEXT")
        return 1

    if not args.test_result:
        print("Empty test results: skipping")
        return 0

    url = str.format(
        "http://{}/prpc/luci.resultsink.v1.Sink/{}",
        sink["address"],
        "ReportTestResults",
    )

    test_result = json.loads(args.test_result)
    add_artifacts_to_test_result(test_result, args.artifacts)

    print(f"Uploading test_result: {test_result}")
    upload_results(test_result, url, sink["auth_token"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
