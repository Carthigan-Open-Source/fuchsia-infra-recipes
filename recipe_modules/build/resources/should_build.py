#!/usr/bin/env python3
# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Analyzes whether the provided changed files affect the build and outputs
whether we should build or not based on the analysis.

This script prints the result as a JSON string to stdout.
Example:
{
  "result": "Build",
  "result_without_explicit_disables": "Build",
  "explicitly_disabled_file_types": false,
}

Example Usage:
  ./should_build.py \
      --build-directory path/to/out/default \
      --source-directory path/to/src \
      --gn-path path/to/gn \
      --changed-files path/to/file1 path/to/file2
"""

import argparse
import dataclasses
import json
import os
import subprocess
import sys


# File types. All known types should be listed in EXT_TO_FILETYPE.
CMAKE = "CMAKE"
COMPONENT_MANIFEST = "COMPONENT_MANIFEST"
CPP = "CPP"
DART = "DART"
FIDL = "FIDL"
GN = "GN"
GO = "GO"
GOLDEN = "GOLDEN"
MARKDOWN = "MARKDOWN"
OWNERS = "OWNERS"
PORTABLE_NETWORK_GRAPHICS = "PORTABLE_NETWORK_GRAPHICS"
PROTOCOL_BUFFER = "PROTOCOL_BUFFER"
PYTHON = "PYTHON"
RESTRUCTURED_TEXT = "RESTRUCTURED_TEXT"
RUST = "RUST"
SERIALIZED_PROTOCOL_BUFFER = "SERIALIZED_PROTOCOL_BUFFER"
SHELL = "SHELL"
UNKNOWN_FILETYPE = "UNKNOWN"
YAML = "YAML"

# A dict mapping file extensions to file types.
# ".h" is intentionally omitted because we can't guarantee they're properly
# listed in .gn files.
EXT_TO_FILETYPE = {
    ".c": CPP,
    ".cc": CPP,
    ".cml": COMPONENT_MANIFEST,
    ".cmake": CMAKE,
    ".cmx": COMPONENT_MANIFEST,
    ".cpp": CPP,
    ".dart": DART,
    ".fidl": FIDL,
    ".gn": GN,
    ".gni": GN,
    ".go": GO,
    ".golden": GOLDEN,
    ".md": MARKDOWN,
    ".pb": SERIALIZED_PROTOCOL_BUFFER,
    ".png": PORTABLE_NETWORK_GRAPHICS,
    ".proto": PROTOCOL_BUFFER,
    ".py": PYTHON,
    ".rs": RUST,
    ".rst": RESTRUCTURED_TEXT,
    ".sh": SHELL,
    ".template": MARKDOWN,
    ".tmpl": MARKDOWN,
    ".yaml": YAML,
}

SUPPORTED_FILETYPES = set(EXT_TO_FILETYPE.values()) | {OWNERS}

# Analysis results.
BUILD = "Build"
NO_BUILD = "NoBuild"

# Possible values of the status from a `gn analyze` output.
FOUND_DEPENDENCY = "Found dependency"
NO_DEPENDENCY = "No dependency"
UNKNOWN_DEPENDENCY = "Found dependency (all)"


@dataclasses.dataclass
class GnAnalyzeInput(object):
    """GnAnalyzeInput represents the parameters for `gn analyze`.

    See `gn help analyze` for more information.
    """

    # The files to use when determining affected targets.
    files: list
    # A list of labels for targets that are needed to run the desired tests.
    test_targets: list
    # A list of labels for targets that should be rebuilt.
    additional_compile_targets: list


@dataclasses.dataclass
class GnAnalyzeOutput(object):
    """GnAnalyzeOutput represents the output of a call to `gn analyze`.

    See `gn help analyze` for more information.
    """

    # A list of targets that are impacted by the input files.
    compile_targets: list = dataclasses.field(default_factory=list)
    # A list of labels for test targets that are impacted by the input files.
    test_targets: list = dataclasses.field(default_factory=list)
    # A list of names from the input that do not exist in the build graph.
    invalid_targets: list = dataclasses.field(default_factory=list)
    # The status of the analyze call.
    status: str = UNKNOWN_DEPENDENCY
    # The error, if present, associated with the analyze call.
    error: str = ""


def filetype(path):
    if os.path.basename(path) == "OWNERS":
        return OWNERS
    ext = os.path.splitext(path)[1]
    return EXT_TO_FILETYPE.get(ext, UNKNOWN_FILETYPE)


def analysis_result(result):
    """Returns a result that signals whether or not a build is required.

    The possible return values are:
    'Build': Signals that the analysis is confident that a build is required.
    'NoBuild':  Signals that the analysis is confident that a build is not
        required.
    {'Unknown': <result>}: Signals that the analysis can not determine whether
        or not a build is required. The result will be truncated if it's too
        large.
    """
    if result in [BUILD, NO_BUILD]:
        return result
    # The result can be huge in the case of GN warnings.
    # Truncate the output to avoid causing problems for BuildBucket.
    # Length is somewhat arbitrary but must be longer than "NoBuild".
    return {"Unknown": result[:256]}


def analyze_build_required(changed_files, gn_path, build_directory, source_directory):
    """Checks whether or not a build is required, given a list of `changed_files`.

    This function will return an analysis result of `Unknown` if any file types are
    considered unsupported.
    """
    if all(filetype(f) in SUPPORTED_FILETYPES for f in changed_files):
        return analyze_files(changed_files, gn_path, build_directory, source_directory)
    else:
        return analysis_result("unsupported file types")


def analyze_files(changed_files, gn_path, build_directory, source_directory):
    """Checks whether or not a build is required, given a list of `changed_files`.

    This function expects all `changed_files` to be of a supported type, and will
    not check them. The `Gn` tool's result will be treated as accurate.
    """
    analysis_input = GnAnalyzeInput(
        files=changed_files, test_targets=[], additional_compile_targets=["all"]
    )
    try:
        output = gn_analyze(analysis_input, gn_path, build_directory, source_directory)
        if output.error:
            return analysis_result("gn error: %s" % output.error)
        if output.status == FOUND_DEPENDENCY:
            return analysis_result(BUILD)
        if output.status == NO_DEPENDENCY:
            return analysis_result(NO_BUILD)
        return analysis_result("gn analyze inconclusive")
    except Exception as e:
        return analysis_result("gn error: %s" % e)


def gn_analyze(analysis_input, gn_path, build_directory, source_directory):
    sys.stderr.write("Analyzing...\n")
    sys.stderr.write("Build Directory: %s\n" % build_directory)
    sys.stderr.write("GN Path: %s\n" % gn_path)
    sys.stderr.write("Changed Files: %s\n" % analysis_input.files)

    gn_cmd = [
        gn_path,
        "analyze",
        build_directory,
        "-",
        "-",
        "--root=%s" % source_directory,
    ]
    p = subprocess.Popen(
        gn_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    stdoutdata, _ = p.communicate(json.dumps(analysis_input.__dict__))
    try:
        output = json.loads(stdoutdata)
    except:
        raise Exception("Failed to parse GN output: %s" % stdoutdata)
    return GnAnalyzeOutput(**output)


def main():
    parser = argparse.ArgumentParser(
        description="Finds and runs tests affected by current change"
    )
    parser.add_argument(
        "--build-directory", required=True, help="The path to the build directory",
    )
    parser.add_argument(
        "--source-directory", required=True, help="The path to the source tree"
    )
    parser.add_argument("--gn-path", required=True, help="The path to the gn tool")
    parser.add_argument(
        "--changed-files",
        required=True,
        nargs="+",
        help="The files that have been changed",
    )
    args = parser.parse_args()

    # Add new file types here to test the build analysis with them before adding
    # them to the list of supported file types.
    disabled_file_types = [GO, PROTOCOL_BUFFER, SERIALIZED_PROTOCOL_BUFFER]
    explicitly_disabled = any(
        filetype(f) in disabled_file_types for f in args.changed_files
    )
    result_without_explicit_disables = analyze_build_required(
        args.changed_files, args.gn_path, args.build_directory, args.source_directory
    )
    result = (
        analysis_result("Explicitly disabled file types present.")
        if explicitly_disabled
        else result_without_explicit_disables
    )
    print(
        json.dumps(
            {
                "result": result,
                "result_without_explicit_disables": result_without_explicit_disables,
                "explicitly_disabled_file_types": explicitly_disabled,
            }
        )
    )


if __name__ == "__main__":
    main()
