#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Reports artifacts uploaded by `gcs-util up` to the local BCID provenance
server (Snoopy), one `snoopy_broker -report-gcs` call per object.

The input is the same upload manifest that was given to `gcs-util up`
(https://fuchsia.googlesource.com/infra/infra/+/main/cmd/gcs-util/up.go), and
the GCS URIs are derived the same way that tool derives them:

* Objects that are not deduplicated are written under the build's namespace
  (unless the manifest destination already starts with it).
* Deduplicated objects (content-addressed blobs and debug symbols, shared by
  many builds) are skipped: they are not specific to this build.
* Directory entries expand to their files, recursively if requested.

The reported digest is the SHA-256 of the uploaded content. Compressed objects
are stored with `Content-Encoding: gzip` and are transparently decompressed on
download, so the digest of the original content is the one consumers compute.
Objects wrapped in a tar archive are skipped for that reason.

Tests: `python3 report_provenance_test.py` in this directory.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import json
import os
import posixpath
import subprocess
import sys
from collections.abc import Iterator, Sequence
from typing import Any

# The content of one uploaded object: the path of a local file, or the bytes
# given inline in the manifest.
Content = str | bytes


def sha256_of(content: Content) -> str:
    """Returns the hex SHA-256 of `content`."""
    if isinstance(content, bytes):
        return hashlib.sha256(content).hexdigest()
    digest = hashlib.sha256()
    with open(content, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def describe(content: Content) -> str:
    """Describes `content` for messages, without dumping inline bytes."""
    if isinstance(content, bytes):
        return f"<{len(content)} inline bytes>"
    return content


def objects(
    manifest: Sequence[dict[str, Any]], namespace: str
) -> Iterator[tuple[str, Content]]:
    """Yields (gcs_path, content) for every reportable object in the manifest.

    GCS object names always use forward slashes, whatever the host OS.
    """
    for upload in manifest:
        # Like gcs-util, any tar header (even an empty one) makes a tar member.
        if upload.get("deduplicate") or upload.get("tar_header") is not None:
            continue
        dest = upload["destination"]
        if not dest.startswith(namespace):
            dest = posixpath.join(namespace, dest)
        source = upload.get("source")
        if source and os.path.isdir(source):
            if upload.get("recursive"):
                for root, _, names in os.walk(source):
                    for name in names:
                        path = os.path.join(root, name)
                        rel = os.path.relpath(path, source).replace(os.sep, "/")
                        yield posixpath.join(dest, rel), path
            else:
                for name in os.listdir(source):
                    path = os.path.join(source, name)
                    if os.path.isfile(path):
                        yield posixpath.join(dest, name), path
        elif source:
            yield dest, source
        elif upload.get("contents"):
            # Go's encoding/json writes []byte as base64.
            yield dest, base64.b64decode(upload["contents"])


def report(
    broker: str, bucket: str, gcs_path: str, content: Content
) -> tuple[str, int, str]:
    """Hashes one object and reports it; runs in a worker thread.

    Returns:
        The object's GCS URI, the exit code (0 on success) and the output.
    """
    uri = f"gs://{bucket}/{gcs_path}"
    try:
        digest = sha256_of(content)
    except OSError as e:
        return uri, 1, f"failed to hash {describe(content)}: {e}"
    proc = subprocess.run(
        [broker, "-report-gcs", "-digest", digest, "-gcs-uri", uri],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    return uri, proc.returncode, proc.stdout.strip()


def report_all(
    broker: str,
    bucket: str,
    namespace: str,
    manifest: Sequence[dict[str, Any]],
    jobs: int,
) -> tuple[int, int]:
    """Reports every reportable object in `manifest`, `jobs` at a time.

    Returns:
        How many objects were reported, and how many failed.
    """
    failures = 0
    reported = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [
            pool.submit(report, broker, bucket, gcs_path, content)
            for gcs_path, content in objects(manifest, namespace)
        ]
        for future in concurrent.futures.as_completed(futures):
            uri, returncode, output = future.result()
            if returncode == 0:
                reported += 1
            else:
                failures += 1
                print(f"failed to report {uri} (exit {returncode}):\n{output}")
    print(f"reported {reported} object(s), {failures} failure(s)")
    return reported, failures


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--broker", required=True, help="Path to snoopy_broker.")
    parser.add_argument("--bucket", required=True, help="GCS bucket uploaded to.")
    parser.add_argument(
        "--namespace", required=True, help="Namespace given to `gcs-util up`."
    )
    parser.add_argument(
        "--manifest-path", required=True, help="Upload manifest given to `gcs-util up`."
    )
    parser.add_argument(
        "-j", type=int, default=8, help="Objects hashed and reported concurrently."
    )
    args = parser.parse_args(argv)

    with open(args.manifest_path) as f:
        manifest = json.load(f)

    _, failures = report_all(args.broker, args.bucket, args.namespace, manifest, args.j)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
