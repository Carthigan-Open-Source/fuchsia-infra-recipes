#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Parses LLVM coverage JSON and FIDL bindings to generate API-level coverage reports."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from typing import Any

SCHEMA_VERSION = 1

_START_ANNOTATION_RE = re.compile(r"//\s*api-coverage-fidl-name:([^\s:]+)\s*$")
_END_ANNOTATION_RE = re.compile(r"//\s*api-coverage-fidl-name:([^\s:]+):end\s*$")


@dataclass
class MethodCoverageResult:
    """Represents the coverage status and location of an annotated FIDL method."""

    method: str
    file: str
    start_line: int
    end_line: int
    covered: bool
    exec_count: int


@dataclass
class FileLineCoverage:
    """Maps line numbers to their execution hit counts for a source file."""

    file_path: str
    line_counts: dict[int, int]


def clean_coverage_filename(path: str) -> str:
    """Cleans a coverage JSON filename so it matches relative paths cleanly."""
    return path.removeprefix("./")


def parse_files_segments(
    files_list: list[dict[str, Any]],
) -> dict[str, FileLineCoverage]:
    """Parses line execution counts from LLVM coverage.json file segments.

    In LLVM segment format:
      [line, col, count, has_count, is_region_entry, is_gap_region]
    We record the execution count for all lines covered by each segment.

    Args:
        files_list: List of file dictionary objects from LLVM coverage JSON.

    Returns:
        A dict mapping clean relative path -> FileLineCoverage instance.
    """
    coverage_map = {}
    for file_item in files_list:
        file_path = file_item.get("filename", "")
        if not file_path:
            continue
        segs = file_item.get("segments", [])
        line_counts = {}
        for idx, segment in enumerate(segs):
            if len(segment) >= 4 and segment[3]:
                start_line = segment[0]
                has_next = (
                    idx + 1 < len(segs)
                    and isinstance(segs[idx + 1], list)
                    and len(segs[idx + 1]) >= 1
                )
                end_line = segs[idx + 1][0] if has_next else start_line
                count = segment[2]
                if end_line == start_line:
                    line_counts[start_line] = max(line_counts.get(start_line, 0), count)
                else:
                    for line_num in range(start_line, end_line):
                        line_counts[line_num] = max(line_counts.get(line_num, 0), count)
        key = clean_coverage_filename(file_path)
        coverage_map[key] = FileLineCoverage(
            file_path=file_path, line_counts=line_counts
        )
    return coverage_map


def analyze_file(
    file_path: str, scan_dir: str, file_coverage: FileLineCoverage | None
) -> list[MethodCoverageResult]:
    """Scans a source file for annotated FIDL methods and returns their coverage details."""
    if not os.path.exists(file_path):
        return []

    with open(file_path, encoding="utf-8", errors="ignore") as f:
        source_lines = f.readlines()

    results: list[MethodCoverageResult] = []
    current_method = None
    method_start_line = None

    for idx, line_content in enumerate(source_lines):
        line_num = idx + 1
        line_clean = line_content.rstrip()

        m_start = _START_ANNOTATION_RE.search(line_clean)
        m_end = _END_ANNOTATION_RE.search(line_clean)

        if m_start:
            current_method = m_start.group(1)
            method_start_line = line_num
        elif m_end:
            method_name = m_end.group(1)
            if current_method == method_name and method_start_line is not None:
                covered = False
                max_exec_count = 0
                for line_idx in range(method_start_line + 1, line_num):
                    if file_coverage and line_idx in file_coverage.line_counts:
                        count = file_coverage.line_counts[line_idx]
                        if count > 0:
                            covered = True
                            max_exec_count = max(max_exec_count, count)

                rel_file = os.path.relpath(file_path, scan_dir)
                results.append(
                    MethodCoverageResult(
                        method=method_name,
                        file=rel_file,
                        start_line=method_start_line,
                        end_line=line_num,
                        covered=covered,
                        exec_count=max_exec_count,
                    )
                )

                current_method = None
                method_start_line = None

    return results


def load_sdk_libraries(scan_dir: str) -> dict[str, str]:
    """Loads SDK library names and their sdk_category from sdk_fidl_json.json."""
    sdk_fidl_path = os.path.join(scan_dir, "sdk_fidl_json.json")
    try:
        with open(sdk_fidl_path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"Warning: Failed to load '{sdk_fidl_path}': {e}", file=sys.stderr)
        return {}

    sdk_libs: dict[str, str] = {}
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and "name" in item and "category" in item:
                sdk_libs[str(item["name"])] = str(item["category"])
    return dict(sorted(sdk_libs.items()))


def write_empty_report(output_json_path: str) -> None:
    """Writes a fallback empty API coverage JSON report."""
    empty_report = {
        "version": SCHEMA_VERSION,
        "summary": {
            "total_methods": 0,
            "covered_methods": 0,
            "coverage_pct": 0.0,
        },
        "sdk_libraries": {},
        "files": {},
    }
    os.makedirs(os.path.dirname(os.path.abspath(output_json_path)), exist_ok=True)
    with open(output_json_path, "w", encoding="utf-8") as f:
        json.dump(empty_report, f, indent=2)


def main() -> int:
    """Main CLI entry point for parsing API coverage."""
    parser = argparse.ArgumentParser(
        description="Parse API coverage from LLVM coverage JSON and FIDL bindings."
    )
    parser.add_argument(
        "--coverage-json",
        required=True,
        help="Path to the input LLVM coverage.json file.",
    )
    parser.add_argument(
        "--scan-dir",
        required=True,
        help="Root directory to scan for annotated FIDL bindings (.cc, .h, .rs).",
    )
    parser.add_argument(
        "--output-json",
        required=True,
        help="Path to write the output api_coverage.json file.",
    )
    opts = parser.parse_args()

    if not os.path.exists(opts.coverage_json):
        print(f"Warning: Coverage JSON '{opts.coverage_json}' not found.")
        write_empty_report(opts.output_json)
        return 0

    if not os.path.exists(opts.scan_dir):
        print(f"Warning: Scan directory '{opts.scan_dir}' not found.")
        write_empty_report(opts.output_json)
        return 0

    with open(opts.coverage_json, encoding="utf-8") as f:
        try:
            coverage_data = json.load(f)
        except Exception as e:
            print(f"Error loading coverage JSON '{opts.coverage_json}': {e}")
            write_empty_report(opts.output_json)
            return 0

    files_list = []
    for item in coverage_data.get("data", []):
        if isinstance(item, dict):
            files_list.extend(item.get("files", []))
    file_coverage_map = parse_files_segments(files_list)

    scan_root = (
        os.path.join(opts.scan_dir, "fidling")
        if os.path.isdir(os.path.join(opts.scan_dir, "fidling"))
        else opts.scan_dir
    )

    files_to_scan = []
    for root, _, files in os.walk(scan_root):
        for file_name in files:
            # We are only dealing with C++ and Rust bindings for now.
            if file_name.endswith((".cc", ".h", ".rs")):
                full_path = os.path.join(root, file_name)
                try:
                    with open(full_path, encoding="utf-8", errors="ignore") as f:
                        content = f.read()
                    if "api-coverage-fidl-name:" in content:
                        files_to_scan.append(full_path)
                except (OSError, UnicodeDecodeError):
                    pass
                except Exception as e:
                    print(
                        f"Warning: Unexpected error reading '{full_path}': {e}",
                        file=sys.stderr,
                    )

    if not files_to_scan:
        print("No files with '// api-coverage-fidl-name:' annotations found.")
        write_empty_report(opts.output_json)
        return 0

    files_data: dict[str, dict[str, list[list[int]]]] = {}
    unique_methods: set[str] = set()
    covered_methods_set: set[str] = set()

    for file_path in sorted(files_to_scan):
        rel_path = os.path.relpath(file_path, opts.scan_dir)
        file_cov = file_coverage_map.get(rel_path)

        file_results = analyze_file(file_path, opts.scan_dir, file_cov)
        if not file_results:
            continue

        file_methods: dict[str, list[list[int]]] = {}
        for res in file_results:
            method_name = res.method
            unique_methods.add(method_name)
            if res.covered:
                covered_methods_set.add(method_name)
            if method_name not in file_methods:
                file_methods[method_name] = []
            file_methods[method_name].append(
                [res.start_line, res.end_line, res.exec_count]
            )

        files_data[rel_path] = dict(sorted(file_methods.items()))

    total_methods = len(unique_methods)
    covered_methods = len(covered_methods_set)
    coverage_pct = (
        round((covered_methods / total_methods) * 100.0, 2)
        if total_methods > 0
        else 0.0
    )

    report = {
        "version": SCHEMA_VERSION,
        "summary": {
            "total_methods": total_methods,
            "covered_methods": covered_methods,
            "coverage_pct": coverage_pct,
        },
        "sdk_libraries": load_sdk_libraries(opts.scan_dir),
        "files": dict(sorted(files_data.items())),
    }

    os.makedirs(os.path.dirname(os.path.abspath(opts.output_json)), exist_ok=True)
    with open(opts.output_json, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    print(
        f"API Coverage Summary: {covered_methods}/{total_methods} methods covered ({coverage_pct}%)."
    )
    print(f"Report written to: {opts.output_json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
