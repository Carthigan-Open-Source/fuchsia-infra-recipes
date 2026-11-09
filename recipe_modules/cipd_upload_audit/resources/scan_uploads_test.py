#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Tests for scan_uploads.py.

Run as a step by the `cipd_upload_audit` recipe module, or locally with:

    python3 recipe_modules/cipd_upload_audit/resources/scan_uploads_test.py
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import tempfile
import unittest
from collections.abc import Sequence
from typing import Any
from unittest import mock

_HERE = pathlib.Path(__file__).resolve().parent
_UNSET = object()


def _load_scan_uploads() -> Any:
    spec = importlib.util.spec_from_file_location(
        "scan_uploads", _HERE / "scan_uploads.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scan_uploads = _load_scan_uploads()

CUTOFF = 1000

# What a fake cipd call does: (exit code, -json-output contents or None to
# leave the file empty, stderr).
Response = tuple[int, Any, str]


def ok(result: Any) -> Response:
    return 0, {"result": result}, ""


def instances(*entries: Any) -> Response:
    return ok({"instances": list(entries)})


def instance(
    registered_by: Any,
    ts: Any = 2000,
    iid: str = "iid",
    pin: Any = _UNSET,
) -> dict:
    return {
        "pin": {"instance_id": iid} if pin is _UNSET else pin,
        "registered_by": registered_by,
        "registered_ts": ts,
    }


class FakeCipd:
    """Stands in for subprocess.run, answering by target in order.

    Once a target's response queue is down to one entry, that last response is
    repeated for any further calls to the same target.
    """

    def __init__(self, responses: dict[str, Sequence[Response]]):
        self.responses = {k: list(v) for k, v in responses.items()}
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess:
        self.calls.append(cmd)
        target = cmd[-1]
        queue = self.responses[target]
        code, payload, stderr = queue.pop(0) if len(queue) > 1 else queue[0]
        out_path = cmd[cmd.index("-json-output") + 1]
        if payload is not None:
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(payload if isinstance(payload, str) else json.dumps(payload))
        return subprocess.CompletedProcess(cmd, code, stdout="", stderr=stderr)

    def count(self, target: str) -> int:
        return sum(1 for c in self.calls if c[-1] == target)


class ScanUploadsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.sleep = mock.patch.object(scan_uploads.time, "sleep").start()
        self.addCleanup(mock.patch.stopall)

    def scan(self, fake: FakeCipd, retries: int = 2) -> dict:
        with mock.patch.object(scan_uploads.subprocess, "run", fake):
            return scan_uploads.scan_prefix(
                cipd="cipd",
                prefix="fuchsia",
                cutoff=CUTOFF,
                retries=retries,
            )

    def test_skips_directories_and_duplicate_packages(self) -> None:
        fake = FakeCipd(
            {
                "fuchsia": [ok(["fuchsia/", "fuchsia/a", "fuchsia/sub/", "fuchsia/a"])],
                "fuchsia/a": [instances(instance("user:dev@google.com", iid="h"))],
            }
        )
        result = self.scan(fake)
        self.assertEqual(result["list_error"], "")
        self.assertEqual(result["package_count"], 1)
        self.assertEqual(result["errors"], [])
        self.assertEqual(fake.count("fuchsia/a"), 1)
        ls = fake.calls[0]
        self.assertEqual(ls[:4], ["cipd", "ls", "-r", "-h"])
        self.assertEqual(ls[-1], "fuchsia")
        self.assertEqual(fake.calls[1][1:4], ["instances", "-limit", "10"])

    def test_drops_instances_older_than_cutoff(self) -> None:
        fake = FakeCipd(
            {
                "fuchsia": [ok(["fuchsia/a"])],
                "fuchsia/a": [
                    instances(
                        instance("user:dev@google.com", ts=CUTOFF - 1, iid="old"),
                        instance("user:dev@google.com", ts=CUTOFF, iid="at_cutoff"),
                        instance("user:dev@google.com", ts=CUTOFF + 1, iid="new"),
                    )
                ],
            }
        )
        result = self.scan(fake)
        self.assertEqual(
            [u["instance_id"] for u in result["uploads"]], ["at_cutoff", "new"]
        )

    def test_spaces_out_every_request(self) -> None:
        fake = FakeCipd(
            {
                "fuchsia": [ok(["fuchsia/a"])],
                "fuchsia/a": [(1, None, "boom"), instances()],
            }
        )
        self.scan(fake)
        spacing = [
            c
            for c in self.sleep.call_args_list
            if c.args == (scan_uploads.REQUEST_INTERVAL_SECONDS,)
        ]
        self.assertEqual(len(spacing), len(fake.calls))

    def test_error_comes_from_json_output_not_log_lines(self) -> None:
        stderr = (
            "[P1 12:00:00.000 client.go:1 W] RPC failed transiently\nError: boom.\n"
        )
        payload = {"error": "real cause", "error_code": "rpc_error", "result": None}
        fake = FakeCipd(
            {"fuchsia": [ok(["fuchsia/a"])], "fuchsia/a": [(1, payload, stderr)]}
        )
        result = self.scan(fake)
        self.assertEqual(
            result["errors"], [{"package": "fuchsia/a", "error": "real cause"}]
        )

    def test_error_falls_back_to_last_stderr_line(self) -> None:
        stderr = (
            "[P1 12:00:00.000 client.go:1 W] log line\nhelper noise\nError: boom.\n"
        )
        fake = FakeCipd(
            {"fuchsia": [ok(["fuchsia/a"])], "fuchsia/a": [(1, None, stderr)]}
        )
        result = self.scan(fake)
        self.assertEqual(result["errors"][0]["error"], "Error: boom.")

    def test_error_without_output_reports_exit_code(self) -> None:
        fake = FakeCipd({"fuchsia": [ok(["fuchsia/a"])], "fuchsia/a": [(3, None, "")]})
        self.assertEqual(self.scan(fake)["errors"][0]["error"], "exit 3")

    def test_transient_errors_are_retried(self) -> None:
        fake = FakeCipd(
            {
                "fuchsia": [ok(["fuchsia/a"])],
                "fuchsia/a": [
                    (1, {"error": "x", "error_code": "rpc_error"}, ""),
                    instances(),
                ],
            }
        )
        result = self.scan(fake)
        self.assertEqual(result["errors"], [])
        self.assertEqual(fake.count("fuchsia/a"), 2)

    def test_retries_are_bounded(self) -> None:
        fake = FakeCipd(
            {"fuchsia": [ok(["fuchsia/a"])], "fuchsia/a": [(1, None, "flake")]}
        )
        self.scan(fake, retries=2)
        self.assertEqual(fake.count("fuchsia/a"), 3)

    def test_permanent_errors_are_not_retried(self) -> None:
        for code in sorted(scan_uploads.PERMANENT_ERROR_CODES):
            with self.subTest(code=code):
                fake = FakeCipd(
                    {
                        "fuchsia": [ok(["fuchsia/a"])],
                        "fuchsia/a": [(1, {"error": "denied", "error_code": code}, "")],
                    }
                )
                result = self.scan(fake)
                self.assertEqual(fake.count("fuchsia/a"), 1)
                self.assertEqual(result["errors"][0]["error"], "denied")

    def test_circuit_breaker_stops_after_consecutive_errors(self) -> None:
        limit = scan_uploads.MAX_CONSECUTIVE_ERRORS
        packages = [f"fuchsia/pkg{i}" for i in range(limit + 5)]
        responses: dict[str, Sequence[Response]] = {"fuchsia": [ok(packages)]}
        # A success resets the consecutive counter; `limit` errors in a row
        # after it trip the breaker before the trailing packages are queried.
        responses["fuchsia/pkg0"] = [(1, None, "err")]
        responses["fuchsia/pkg1"] = [instances()]
        for p in packages[2:]:
            responses[p] = [(1, None, "err")]
        fake = FakeCipd(responses)
        result = self.scan(fake, retries=0)
        self.assertEqual(result["package_count"], limit + 5)
        self.assertEqual(len(result["errors"]), 1 + limit)
        self.assertEqual(fake.count(packages[1 + limit]), 1)
        self.assertEqual(fake.count(packages[2 + limit]), 0)

    def test_list_error(self) -> None:
        fake = FakeCipd(
            {"fuchsia": [(1, {"error": "no access", "error_code": "auth_error"}, "")]}
        )
        result = self.scan(fake)
        self.assertEqual(result["list_error"], "no access")
        self.assertEqual(result["package_count"], 0)
        self.assertEqual(fake.count("fuchsia"), 1)

    def test_empty_listing(self) -> None:
        for listing in ([], None, ["fuchsia/"]):
            with self.subTest(listing=listing):
                result = self.scan(FakeCipd({"fuchsia": [ok(listing)]}))
                self.assertEqual(result["list_error"], "")
                self.assertEqual(result["package_count"], 0)

    def test_malformed_listing_is_a_list_error(self) -> None:
        for listing in ({"a": 1}, [1, 2], "fuchsia/a"):
            with self.subTest(listing=listing):
                result = self.scan(FakeCipd({"fuchsia": [ok(listing)]}))
                self.assertIn("unexpected", result["list_error"])

    def test_non_json_output_is_retried_then_reported(self) -> None:
        fake = FakeCipd(
            {"fuchsia": [ok(["fuchsia/a"])], "fuchsia/a": [(0, "not json", "")]}
        )
        result = self.scan(fake, retries=1)
        self.assertEqual(fake.count("fuchsia/a"), 2)
        self.assertIn("not a JSON object", result["errors"][0]["error"])

    def test_malformed_instances_are_per_package_errors(self) -> None:
        malformed = {
            "payload_list": (0, [1], ""),
            "result_list": ok([1]),
            "instances_dict": ok({"instances": {"a": 1}}),
            "instance_not_dict": instances("x"),
            "pin_not_dict": instances(instance("user:a", pin="x")),
            "ts_missing": ok({"instances": [{"registered_by": "user:a"}]}),
            "ts_null": instances(instance("user:a", ts=None)),
            "ts_string": instances(instance("user:a", ts="2000")),
            "ts_bool": instances(instance("user:a", ts=True)),
            "registered_by_int": instances(instance(5)),
        }
        for name, response in malformed.items():
            with self.subTest(name=name):
                fake = FakeCipd(
                    {
                        "fuchsia": [ok(["fuchsia/bad", "fuchsia/good"])],
                        "fuchsia/bad": [response],
                        "fuchsia/good": [instances(instance("user:dev@google.com"))],
                    }
                )
                result = self.scan(fake, retries=0)
                self.assertEqual(
                    [e["package"] for e in result["errors"]], ["fuchsia/bad"]
                )
                self.assertEqual(
                    [u["package"] for u in result["uploads"]], ["fuchsia/good"]
                )

    def test_null_pin_is_tolerated(self) -> None:
        fake = FakeCipd(
            {
                "fuchsia": [ok(["fuchsia/a"])],
                "fuchsia/a": [instances(instance("user:a", pin=None))],
            }
        )
        result = self.scan(fake)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["uploads"][0]["instance_id"], "")

    def test_classify(self) -> None:
        cases = {
            "user:dev@google.com": "human",
            "anonymous:anonymous": "human",
            "bot:host": "human",
            "user:44@developer.gserviceaccount.com": "human",
            "user:app@appspot.gserviceaccount.com": "human",
            "user:me@personal-project.iam.gserviceaccount.com": "human",
            "user:old@fuchsia-infra.iam.gserviceaccount.com": "legacy",
            "user:Old@Fuchsia-Infra.IAM.gserviceaccount.com": "legacy",
            "user:ci@fuchsia-service-accounts.iam.gserviceaccount.com": None,
            "user:ci@fuchsia-internal-service-accts.iam.gserviceaccount.com": None,
            "user:ci@pigweed-service-accounts.iam.gserviceaccount.com": None,
            "user:ci@pw-internal-service-accounts.iam.gserviceaccount.com": None,
            "user:ci@chops-service-accounts.iam.gserviceaccount.com": None,
            "user:CI@fuchsia-service-accounts.iam.GServiceAccount.com": None,
        }
        for identity, expected in cases.items():
            with self.subTest(identity=identity):
                self.assertEqual(scan_uploads.classify(identity), expected)

    def test_main_writes_output_json(self) -> None:
        fake = FakeCipd(
            {
                "fuchsia": [ok(["fuchsia/a"])],
                "fuchsia/a": [
                    instances(
                        instance("user:dev@google.com", iid="h"),
                        instance(
                            "user:old@fuchsia-infra.iam.gserviceaccount.com", iid="l"
                        ),
                        instance(
                            "user:ci@fuchsia-service-accounts.iam.gserviceaccount.com"
                        ),
                    )
                ],
            }
        )
        with (
            tempfile.NamedTemporaryFile("w", suffix=".json") as f_in,
            tempfile.NamedTemporaryFile("r", suffix=".json") as f_out,
            mock.patch.object(scan_uploads.subprocess, "run", fake),
        ):
            json.dump(
                {
                    "cipd": "cipd",
                    "prefixes": ["fuchsia"],
                    "cutoff": CUTOFF,
                    "retries": 0,
                },
                f_in,
            )
            f_in.flush()
            rc = scan_uploads.main(["--input", f_in.name, "--output", f_out.name])
            self.assertEqual(rc, 0)
            payload = json.load(f_out)
            self.assertEqual(
                payload,
                {
                    "prefixes": {
                        "fuchsia": {
                            "list_error": "",
                            "package_count": 1,
                            "uploads": [
                                {
                                    "package": "fuchsia/a",
                                    "instance_id": "h",
                                    "registered_by": "user:dev@google.com",
                                    "registered_ts": 2000,
                                    "kind": "human",
                                },
                                {
                                    "package": "fuchsia/a",
                                    "instance_id": "l",
                                    "registered_by": (
                                        "user:old@fuchsia-infra.iam.gserviceaccount.com"
                                    ),
                                    "registered_ts": 2000,
                                    "kind": "legacy",
                                },
                            ],
                            "errors": [],
                        }
                    }
                },
            )


if __name__ == "__main__":
    unittest.main()
