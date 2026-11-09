#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Collects recent non-automated CIPD uploads for a set of top-level prefixes.

CIPD has no batch metadata RPC -- `cipd instances` takes one package -- so
auditing the Fuchsia prefixes needs a few thousand calls, far too many to run
as individual recipe steps. This runs them one at a time inside a single step.

Calls are deliberately serial and spaced out: CIPD has no request quota to
protect it, so this stays well below a rate that would be noticeable. This is a
periodic audit on a cheap VM, so a run measured in minutes costs nothing.

Most recent instances are uploaded by builders' service accounts. Those are
dropped here so the output stays small; everything else (humans, unallowlisted
service accounts, and legacy service accounts) is classified and returned for
the recipe module to compare against the previous build's state.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from typing import Any

# Pause between CIPD requests. CIPD does not rate-limit us, so it is on us not
# to hammer it; a slow audit is free but a throttled backend is not.
REQUEST_INTERVAL_SECONDS = 0.1

INSTANCE_LIMIT = 10

# Stop querying a prefix after this many back-to-back package failures so a
# degraded CIPD backend fails fast via the module's error-ratio check instead
# of burning the step timeout on per-package retries and losing the JSON output.
MAX_CONSECUTIVE_ERRORS = 20

HUMAN = "human"
LEGACY = "legacy"

LEGACY_SERVICE_ACCOUNT_SUFFIXES = ("@fuchsia-infra.iam.gserviceaccount.com",)

# GCP projects whose service accounts run builders and packagers that are
# expected to upload CIPD packages (from the Fuchsia, Turquoise, and Pigweed
# LUCI configs' accounts.star files).
BUILDER_SERVICE_ACCOUNT_SUFFIXES = (
    "@android-build-farm.iam.gserviceaccount.com",
    "@chops-service-accounts.iam.gserviceaccount.com",
    "@fuchsia-hsp.iam.gserviceaccount.com",
    "@fuchsia-infra-ci.iam.gserviceaccount.com",
    "@fuchsia-internal-service-accts.iam.gserviceaccount.com",
    "@fuchsia-service-accounts.iam.gserviceaccount.com",
    "@pigweed-service-accounts.iam.gserviceaccount.com",
    "@pw-internal-service-accounts.iam.gserviceaccount.com",
)

# cipderr codes (luci-go cipd/common/cipderr) that retrying cannot fix. cipd
# already retries transient RPC errors itself, so retrying these here would
# only multiply the time a lost ACL takes to surface.
PERMANENT_ERROR_CODES = frozenset(
    {"auth_error", "bad_argument_error", "invalid_version_error"}
)


def _read_json(path: str) -> object | None:
    """Returns the parsed contents of `path`, or None if it is not JSON."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _failure(proc: subprocess.CompletedProcess, payload: object) -> tuple[str, str]:
    """Returns (error message, cipderr code) for a failed cipd invocation.

    cipd writes the error to -json-output even when it fails. Its stderr is
    noisy (log lines, credential helper output), so it is only a fallback;
    the last line is the closest to the cause.
    """
    if isinstance(payload, dict) and isinstance(payload.get("error"), str):
        code = payload.get("error_code")
        return payload["error"], code if isinstance(code, str) else ""
    raw = (proc.stderr or "").strip() or (proc.stdout or "")
    lines = [l.strip() for l in raw.splitlines() if l.strip()]
    return (lines[-1] if lines else f"exit {proc.returncode}"), ""


def run_cipd_json(
    cipd: str,
    flags: list[str],
    target: str,
    retries: int,
) -> tuple[object | None, str]:
    """Runs a cipd subcommand with -json-output, retrying transient failures.

    cipd requires flags before the positional argument
    (`cipd ls -r -h -json-output FILE PREFIX`); putting the prefix first makes
    `ls` fail with "expecting from 0 to 1 positional arguments".
    """
    error = ""
    for attempt in range(retries + 1):
        if attempt:
            # Jittered, so a blip doesn't turn into a tight retry loop.
            time.sleep(min(2 ** (attempt - 1), 8) * (0.5 + random.random()))
        # Every request, retries included, is spaced out.
        time.sleep(REQUEST_INTERVAL_SECONDS)

        handle, out_path = tempfile.mkstemp(suffix=".json")
        os.close(handle)
        try:
            try:
                proc = subprocess.run(
                    [cipd, *flags, "-json-output", out_path, target],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            except OSError as e:
                error = str(e)
                continue
            payload = _read_json(out_path)
        finally:
            try:
                os.remove(out_path)
            except OSError:
                pass

        if proc.returncode != 0:
            error, code = _failure(proc, payload)
            if code in PERMANENT_ERROR_CODES:
                break
            continue
        if not isinstance(payload, dict):
            error = "unexpected -json-output: not a JSON object"
            continue
        return payload.get("result"), ""
    return None, error


def list_packages(cipd: str, prefix: str, retries: int) -> tuple[list[str], str]:
    """Lists every package under `prefix` recursively, including hidden ones.

    `cipd ls -r` returns sub-directories (with a trailing slash) as well as
    packages; only packages have instances, so directories are skipped.
    """
    result, error = run_cipd_json(cipd, ["ls", "-r", "-h"], prefix, retries)
    if error:
        return [], error
    if result is None:
        result = []
    if not isinstance(result, list) or not all(isinstance(e, str) for e in result):
        return [], "unexpected `cipd ls` output: not a list of strings"

    packages = []
    seen = set()
    for entry in result:
        if not entry or entry.endswith("/") or entry in seen:
            continue
        seen.add(entry)
        packages.append(entry)
    return packages, ""


def parse_instances(result: object) -> list[tuple[str, str, float]]:
    """Returns (registered_by, instance_id, registered_ts) for each instance.

    Raises ValueError if `cipd instances` output is not shaped as expected,
    so the package is reported as an error rather than silently skipped (an
    instance without a timestamp would otherwise look old).
    """
    if result is None:
        return []
    if not isinstance(result, dict):
        raise ValueError("result is not an object")
    instances = result.get("instances") or []
    if not isinstance(instances, list):
        raise ValueError("instances is not a list")
    parsed = []
    for instance in instances:
        if not isinstance(instance, dict):
            raise ValueError("instance is not an object")
        registered_ts = instance.get("registered_ts")
        if isinstance(registered_ts, bool) or not isinstance(
            registered_ts, (int, float)
        ):
            raise ValueError(f"bad registered_ts: {registered_ts!r}")
        registered_by = instance.get("registered_by") or ""
        pin = instance.get("pin") or {}
        if not isinstance(registered_by, str) or not isinstance(pin, dict):
            raise ValueError("bad registered_by or pin")
        parsed.append((registered_by, str(pin.get("instance_id") or ""), registered_ts))
    return parsed


def classify(registered_by: str) -> str | None:
    """Returns the list an uploader belongs on, or None if it is a builder.

    Only service accounts in the known builder GCP projects count as automated.
    Any other identity (a human user, an unallowlisted service account such as
    `@appspot`/`@developer.gserviceaccount.com` or a personal GCP project,
    `anonymous:`, `bot:`, ...) is reported on the `human` list so unexpected
    uploaders are never silently skipped.
    """
    lower = registered_by.lower()
    if any(lower.endswith(s) for s in LEGACY_SERVICE_ACCOUNT_SUFFIXES):
        return LEGACY
    if any(lower.endswith(s) for s in BUILDER_SERVICE_ACCOUNT_SUFFIXES):
        return None
    return HUMAN


def scan_prefix(
    cipd: str,
    prefix: str,
    cutoff: float,
    retries: int,
) -> dict[str, Any]:
    """Collects reportable uploads newer than `cutoff` under a single prefix."""
    packages, list_error = list_packages(cipd, prefix, retries)

    uploads = []
    errors = []
    consecutive_errors = 0
    for package in packages:
        if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
            break
        result, error = run_cipd_json(
            cipd, ["instances", "-limit", str(INSTANCE_LIMIT)], package, retries
        )
        if error:
            errors.append({"package": package, "error": error})
            consecutive_errors += 1
            continue
        try:
            instances = parse_instances(result)
        except ValueError as e:
            errors.append(
                {
                    "package": package,
                    "error": f"unexpected `cipd instances` output: {e}",
                }
            )
            consecutive_errors += 1
            continue
        consecutive_errors = 0
        for registered_by, instance_id, registered_ts in instances:
            if registered_ts < cutoff:
                continue
            kind = classify(registered_by)
            if kind is None:
                continue
            uploads.append(
                {
                    "package": package,
                    "instance_id": instance_id,
                    "registered_by": registered_by,
                    "registered_ts": registered_ts,
                    "kind": kind,
                }
            )

    return {
        "list_error": list_error,
        "package_count": len(packages),
        "uploads": uploads,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scan CIPD prefixes for recent non-automated uploads."
    )
    parser.add_argument("--input", required=True, help="Path to JSON input file.")
    parser.add_argument("--output", required=True, help="Path to JSON output file.")
    args = parser.parse_args(argv)

    with open(args.input, encoding="utf-8") as f:
        config = json.load(f)

    results = {}
    for prefix in config["prefixes"]:
        start = time.time()
        results[prefix] = scan_prefix(
            cipd=config["cipd"],
            prefix=prefix,
            cutoff=config["cutoff"],
            retries=config["retries"],
        )
        result = results[prefix]
        print(
            f"{prefix}: {result['package_count']} packages, "
            f"{len(result['uploads'])} reportable uploads, "
            f"{len(result['errors'])} errors "
            f"in {time.time() - start:.1f}s",
            flush=True,
        )
        if result["list_error"]:
            print(f"  ls {prefix}: {result['list_error']}", file=sys.stderr, flush=True)
        for error in result["errors"]:
            print(
                f"  instances {error['package']}: {error['error']}",
                file=sys.stderr,
                flush=True,
            )

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump({"prefixes": results}, f)

    # Failures are reported in the payload, so that the recipe module decides
    # how many of them a run can tolerate.
    return 0


if __name__ == "__main__":
    sys.exit(main())
