#!/usr/bin/env python3
# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import argparse
import ast
import dataclasses
import json
import os


@dataclasses.dataclass
class Finding:
    line: int
    col: int
    message: str


def main():
    parser = argparse.ArgumentParser(description="Enforce the recipe style guide")
    parser.add_argument("filename", help="Name of the file to check.")
    args = parser.parse_args()

    with open(args.filename) as f:
        tree = ast.parse(f.read(), filename=args.filename)

    findings = []

    path_parts = args.filename.split(os.sep)
    if path_parts[0] == "recipes" and not any(
        p.endswith(".resources") for p in path_parts
    ):
        findings.extend(check_recipe_function_naming(tree))
    print(json.dumps([dataclasses.asdict(f) for f in findings], indent=2))


def check_recipe_function_naming(tree: ast.AST):
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            if node.name.startswith("_"):
                yield Finding(
                    line=node.lineno,
                    col=node.col_offset,
                    message=f"{node.name} should not start with an underscore",
                )


if __name__ == "__main__":
    main()
