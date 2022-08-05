# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# [VPYTHON:BEGIN]
# python_version: "3.8"
# wheel: <
#   name: "infra/python/wheels/idna-py2_py3"
#   version: "version:2.10"
# >
# wheel: <
#   name: "infra/python/wheels/urllib3-py2_py3"
#   version: "version:1.26.4"
# >
# wheel: <
#   name: "infra/python/wheels/certifi-py2_py3"
#   version: "version:2020.12.5"
# >
# wheel: <
#   name: "infra/python/wheels/chardet-py2_py3"
#   version: "version:4.0.0"
# >
# wheel: <
#   name: "infra/python/wheels/requests-py2_py3"
#   version: "version:2.25.1"
# >
# [VPYTHON:END]

import json
import argparse
import os
import sys
import requests


def upload_results(test_results, url, auth_token):
    res = requests.post(
        url,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": "ResultSink %s" % auth_token,
        },
        data=test_results,
    )
    res.raise_for_status()


def main():
    parser = argparse.ArgumentParser(
        description="Uploads the input to resultdb. The input is expected to be \
        a json conforming to a ReportTestResultsRequest"
    )

    parser.add_argument(
        "test_results",
        action="store",
        help="json string to upload to ResultDB",
    )

    args = parser.parse_args()

    sink = None
    if "LUCI_CONTEXT" in os.environ:
        with open(os.environ["LUCI_CONTEXT"], encoding="utf-8") as f:
            sink = json.load(f)["result_sink"]
    if sink is None:
        print("result_sink not defined in LUCI_CONTEXT")
        return 1

    if not args.test_results:
        print("Empty test results: skipping")
        return 0

    url = str.format(
        "http://{}/prpc/luci.resultsink.v1.Sink/{}",
        sink["address"],
        "ReportTestResults",
    )

    upload_results(args.test_results, url, sink["auth_token"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
