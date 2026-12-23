#!/usr/bin/env python3
# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import argparse
import ast
import dataclasses
import json
import os
from collections.abc import Iterator


@dataclasses.dataclass
class Finding:
    message: str
    line: int
    col: int = 0
    end_line: int = 0
    end_col: int = 0
    replacements: list[str] = dataclasses.field(default_factory=list)
    level: str = "error"


def main():
    parser = argparse.ArgumentParser(description="Enforce the recipe style guide")
    parser.add_argument("filename", help="Name of the file to check.")
    args = parser.parse_args()

    with open(args.filename) as f:
        tree = ast.parse(f.read(), filename=args.filename)

    findings = []

    if is_recipe_file(args.filename):
        findings.extend(check_recipe_function_naming(tree))
        findings.extend(check_recipe_function_ordering(tree))
        findings.extend(check_test_call_args(tree))
        # All production recipes tests must pass typed protobuf messages
        # (or $-prefixed module dicts) to api.properties(), while
        # recipe_modules/*/(tests|examples)/ files without a PROPERTIES
        # declaration may pass ad-hoc test-harness flags read via
        # api.properties.get().
        if args.filename.split(os.sep)[0] == "recipes" or _has_properties_declaration(
            tree
        ):
            findings.extend(check_test_properties_args(tree))
        # Only production recipes must use wrap_run_steps, test recipes don't
        # need to.
        if args.filename.split(os.sep)[0] == "recipes":
            findings.extend(check_wrap_run_steps(tree))

    print(
        json.dumps(
            [{"filepath": args.filename, **dataclasses.asdict(f)} for f in findings],
            indent=2,
        )
    )


def is_recipe_file(path):
    if not path.endswith(".py"):
        return False

    path_parts = path.split(os.sep)
    if any(p.endswith(".resources") for p in path_parts):
        return False
    if path_parts[0] == "recipes":
        return True
    if path_parts[0] == "recipe_modules" and path_parts[-2] in ("tests", "examples"):
        return True
    return False


def _has_properties_declaration(tree: ast.Module) -> bool:
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "PROPERTIES":
                    return True
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name) and stmt.target.id == "PROPERTIES":
                return True
    return False


def check_recipe_function_naming(tree: ast.Module):
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name.startswith("_"):
            # node.col_offset is the column of the "def" keyword, but it's nicer
            # if we only highlight the function name instead of the whole "def"
            # line. Note that this is fragile, as it assumes only one space
            # between the "def" keyword and the function name, which may not be
            # the case if the code has not been auto-formatted.
            col = node.col_offset + len("def ") + 1
            yield Finding(
                line=node.lineno,
                end_line=node.lineno,
                col=col,
                end_col=col + len(node.name),
                message=f"{node.name} should not start with an underscore",
                replacements=[node.name.lstrip("_")],
            )


def check_recipe_function_ordering(tree: ast.Module):
    function_defs = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    for index, node in enumerate(function_defs):
        if node.name == "RunSteps" and index != 0:
            yield Finding(
                line=node.lineno,
                end_line=node.lineno,
                message=(
                    f"{node.name} should be the first function in a recipe. "
                    "Helper functions should be between RunSteps and GenTests."
                ),
            )
        if node.name == "GenTests" and index != len(function_defs) - 1:
            yield Finding(
                line=node.lineno,
                end_line=node.lineno,
                message=(
                    f"{node.name} should be the last function in a recipe. "
                    "Helper functions should be between RunSteps and GenTests."
                ),
            )


def check_test_call_args(tree: ast.AST):
    """Check for test cases with multiple positional args.

    The positional argument syntax for tests was only supported to work around
    ugly formatting by yapf of large summations, but since our recipes don't use
    yapf, summation formatting is perfectly readable and there's no reason to
    use the positional argument syntax.

    Checks not only for `api.test()` calls, but any `yield`ed function call
    within a `GenTests` function.

    BAD:
        yield api.test(
            "foo",
            api.step_data(...),
            api.step_data(...),
        )

    GOOD:
        yield (
            api.test("foo")
            + api.step_data(...)
            + api.step_data(...)
        )
    """
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != "GenTests":
            continue

        for subnode in ast.walk(node):
            if not isinstance(subnode, ast.Expr):
                continue
            if not isinstance(subnode.value, ast.Yield):
                continue

            yield_value = subnode.value.value
            if yield_value is None:
                continue

            call = None
            if isinstance(yield_value, ast.Call):
                call = yield_value
            elif isinstance(yield_value, ast.BinOp):
                curr = yield_value
                while isinstance(curr, ast.BinOp):
                    curr = curr.left
                if isinstance(curr, ast.Call):
                    call = curr

            # The only positional argument to a `yield api.test(...)` call
            # should be the test name. Any other positional arguments are
            # assumed to be test data that should instead be passed via
            # summation.
            if call and len(call.args) > 1:
                assert call.end_lineno is not None
                assert call.end_col_offset is not None
                yield Finding(
                    message=(
                        "tests should provide step data via summation instead of "
                        "positional arguments"
                    ),
                    line=call.lineno,
                    end_line=call.end_lineno,
                    col=call.col_offset + 1,
                    end_col=call.end_col_offset + 1,
                )


def check_test_properties_args(tree: ast.AST) -> Iterator[Finding]:
    """Check that api.properties() only receives positional protobuf messages.

    Passing arbitrary keyword arguments or dictionary unpacks to
    api.properties() bypasses protobuf type checking and can lead to silent
    attribute errors or properties leaking into child builds. Keyword arguments
    are only permitted for '$'-prefixed module property dictionaries unpacked
    via literal **{"$module": ...}.
    """
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "properties"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "api"
        ):
            continue

        for kw in node.keywords:
            is_allowed = (
                kw.arg is None
                and isinstance(kw.value, ast.Dict)
                and len(kw.value.keys) > 0
                and all(
                    isinstance(k, ast.Constant)
                    and isinstance(k.value, str)
                    and k.value.startswith("$")
                    for k in kw.value.keys
                )
            )
            if not is_allowed:
                assert node.end_lineno is not None
                assert node.end_col_offset is not None
                yield Finding(
                    message=(
                        "pass a protobuf message instance positionally to api.properties() "
                        "(e.g. api.properties(InputProperties(...))) instead of keyword "
                        "arguments; only '$'-prefixed module properties may be unpacked via "
                        '**{"$module": ...}'
                    ),
                    line=node.lineno,
                    end_line=node.end_lineno,
                    col=node.col_offset + 1,
                    end_col=node.end_col_offset + 1,
                )
                break


def check_wrap_run_steps(tree: ast.Module):
    """Check that RunSteps is decorated with @wrap_run_steps.

    This ensures that every recipe share common same pre- and post-processing
    logic.
    """
    run_steps_node = None
    imported = False

    for node in tree.body:
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "RECIPE_MODULES.fuchsia.raw_result.api"
        ):
            for alias in node.names:
                if alias.name == "wrap_run_steps":
                    imported = True
        elif isinstance(node, ast.FunctionDef) and node.name == "RunSteps":
            run_steps_node = node

    if run_steps_node:
        decorated = False
        for decorator in run_steps_node.decorator_list:
            if isinstance(decorator, ast.Name) and decorator.id == "wrap_run_steps":
                decorated = True
                break

        if not decorated:
            yield Finding(
                line=run_steps_node.lineno,
                end_line=run_steps_node.lineno,
                message="RunSteps must be wrapped with @wrap_run_steps from the raw_result recipe module",
            )
        elif not imported:
            yield Finding(
                line=run_steps_node.lineno,
                end_line=run_steps_node.lineno,
                message="wrap_run_steps must be imported from RECIPE_MODULES.fuchsia.raw_result.api",
            )


if __name__ == "__main__":
    main()
