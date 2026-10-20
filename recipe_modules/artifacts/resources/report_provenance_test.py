#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Tests for report_provenance.py.

Not yet run by CI/CQ; run it by hand from this directory:

    python3 report_provenance_test.py
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import pathlib
import stat
import tempfile
import unittest
from collections.abc import Sequence
from typing import Any

_HERE = pathlib.Path(__file__).resolve().parent


def _load_report_provenance() -> Any:
    spec = importlib.util.spec_from_file_location(
        "report_provenance", _HERE / "report_provenance.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


report_provenance = _load_report_provenance()

# Fake snoopy_broker: appends its arguments to broker.log next to itself, and
# fails for URIs containing "fail-me".
_FAKE_BROKER = """#!/bin/bash
echo "$@" >> "$(dirname "$0")/broker.log"
case "$*" in *fail-me*) echo "simulated failure"; exit 3;; esac
"""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ReportProvenanceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(
            lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True)
        )
        self.src = self.tmp / "src"
        (self.src / "d" / "sub").mkdir(parents=True)
        (self.src / "a.txt").write_bytes(b"hello")
        (self.src / "d" / "x.bin").write_bytes(b"x")
        (self.src / "d" / "sub" / "y.bin").write_bytes(b"y")
        self.broker = self.tmp / "broker.sh"
        self.broker.write_text(_FAKE_BROKER)
        self.broker.chmod(self.broker.stat().st_mode | stat.S_IEXEC)
        self.broker_log = self.tmp / "broker.log"

    def _broker_calls(self) -> list[str]:
        if not self.broker_log.exists():
            return []
        return sorted(self.broker_log.read_text().splitlines())

    def _run(
        self, manifest: Sequence[dict[str, Any]], namespace: str = "builds/123"
    ) -> int:
        manifest_path = self.tmp / "manifest.json"
        manifest_path.write_text(json.dumps(manifest))
        return report_provenance.main(
            [
                "--broker",
                str(self.broker),
                "--bucket",
                "bkt",
                "--namespace",
                namespace,
                "--manifest-path",
                str(manifest_path),
            ]
        )

    def test_objects_mirrors_gcs_util_destinations(self) -> None:
        manifest = [
            {"source": str(self.src / "a.txt"), "destination": "a.txt"},
            # Deduplicated objects and tar members are not reported.
            {
                "source": str(self.src / "a.txt"),
                "destination": "blobs/1",
                "deduplicate": True,
            },
            {
                "source": str(self.src / "a.txt"),
                "destination": "t.txt",
                "tar_header": {},
            },
            # Directories expand to their top-level files, or all files recursively.
            {"source": str(self.src / "d"), "destination": "flat"},
            {"source": str(self.src / "d"), "destination": "deep", "recursive": True},
            # Inline contents are base64 (Go's encoding/json for []byte).
            {
                "contents": base64.b64encode(b"inline").decode(),
                "destination": "inline.txt",
            },
            # A destination that already carries the namespace is not prefixed again.
            {
                "source": str(self.src / "a.txt"),
                "destination": "builds/123/already",
                "compress": True,
            },
        ]

        got = sorted(
            (path, content if isinstance(content, bytes) else os.path.basename(content))
            for path, content in report_provenance.objects(manifest, "builds/123")
        )

        self.assertEqual(
            got,
            [
                ("builds/123/a.txt", "a.txt"),
                ("builds/123/already", "a.txt"),
                ("builds/123/deep/sub/y.bin", "y.bin"),
                ("builds/123/deep/x.bin", "x.bin"),
                ("builds/123/flat/x.bin", "x.bin"),
                ("builds/123/inline.txt", b"inline"),
            ],
        )

    def test_reports_sha256_of_content(self) -> None:
        manifest = [
            {"source": str(self.src / "a.txt"), "destination": "a.txt"},
            {
                "contents": base64.b64encode(b"inline").decode(),
                "destination": "inline.txt",
            },
        ]

        self.assertEqual(self._run(manifest), 0)

        self.assertEqual(
            self._broker_calls(),
            sorted(
                [
                    f"-report-gcs -digest {_sha256(b'hello')} -gcs-uri gs://bkt/builds/123/a.txt",
                    f"-report-gcs -digest {_sha256(b'inline')} -gcs-uri gs://bkt/builds/123/inline.txt",
                ]
            ),
        )

    def test_broker_failure_fails_the_run_but_reports_the_rest(self) -> None:
        manifest = [
            {"source": str(self.src / "a.txt"), "destination": "fail-me.txt"},
            {"source": str(self.src / "a.txt"), "destination": "ok.txt"},
        ]

        self.assertEqual(self._run(manifest), 1)

        self.assertEqual(len(self._broker_calls()), 2)

    def test_unreadable_source_is_a_failure_not_a_crash(self) -> None:
        manifest = [
            {"source": str(self.src / "missing.bin"), "destination": "missing.bin"},
            {"source": str(self.src / "a.txt"), "destination": "ok.txt"},
        ]

        self.assertEqual(self._run(manifest), 1)

        self.assertEqual(
            self._broker_calls(),
            [
                f"-report-gcs -digest {_sha256(b'hello')} -gcs-uri gs://bkt/builds/123/ok.txt"
            ],
        )

    def test_describe_does_not_dump_inline_bytes(self) -> None:
        self.assertEqual(
            report_provenance.describe(b"\x00" * 4096), "<4096 inline bytes>"
        )
        self.assertEqual(report_provenance.describe("/some/file"), "/some/file")


if __name__ == "__main__":
    unittest.main()
