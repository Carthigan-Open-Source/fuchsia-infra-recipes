#!/usr/bin/env python3
# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Writes an output file after substituting ${} placeholders in the input file."""
import os
import json
import argparse
import string


class LUCIConfigError(Exception):
    pass


def _get_luci_ctx_cfg():
    luci_ctx_path = os.environ.get("LUCI_CONTEXT")
    if not luci_ctx_path:
        raise LUCIConfigError("LUCI_CONTEXT environment variable does not exist")
    try:
        with open(luci_ctx_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        raise LUCIConfigError(
            f"LUCI_CONTEXT points to '{luci_ctx_path}' that is not valid JSON"
        ) from e
    except OSError as e:
        raise LUCIConfigError(
            f"LUCI_CONTEXT points to '{luci_ctx_path}' that cannot be opened"
        ) from e


def _eval_luci_ctx_placeholders():
    cfg = _get_luci_ctx_cfg()
    port = cfg["local_auth"]["rpc_port"]
    return {
        # Host on which to connect to the LUCI auth server
        "luci_context_host": "localhost",
        # Port at which to connect to the LUCI auth server
        "luci_context_port": port,
    }


def _eval_placeholders():
    placeholders = {}
    placeholders.update(_eval_luci_ctx_placeholders())
    return placeholders


def main():
    parser = argparse.ArgumentParser(
        description="Writes an output file after substituting ${} placeholders in the input file.",
    )
    parser.add_argument("-i", "--input", required=True, help="Path to innput file")
    parser.add_argument("-o", "--output", required=True, help="Path to output file")
    args = parser.parse_args()

    placeholders = _eval_placeholders()

    with open(args.input, "r", encoding="utf-8") as in_file, open(
        args.output, "w", encoding="utf-8"
    ) as out_file:
        for line in in_file:
            rendered_line = string.Template(line).substitute(**placeholders)
            out_file.write(rendered_line)
            out_file.write("\n")


if __name__ == "__main__":
    main()
