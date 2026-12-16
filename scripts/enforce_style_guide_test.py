#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import ast
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

# Ensure scripts directory is in sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))

import enforce_style_guide


class TestHasPropertiesDeclaration(unittest.TestCase):
    def test_assign(self) -> None:
        tree = ast.parse("PROPERTIES = InputProperties")
        self.assertTrue(enforce_style_guide._has_properties_declaration(tree))

    def test_ann_assign(self) -> None:
        tree = ast.parse("PROPERTIES: type[InputProperties] = InputProperties")
        self.assertTrue(enforce_style_guide._has_properties_declaration(tree))

    def test_no_properties(self) -> None:
        tree = ast.parse("NOT_PROPERTIES = InputProperties")
        self.assertFalse(enforce_style_guide._has_properties_declaration(tree))


_ALLOWED_PROPERTIES_CALLS = {
    "input_properties": 'api.properties(InputProperties(foo="bar"))',
    "non_input_properties_proto": 'api.properties(Options(foo="bar"))',
    "parse_dict": "api.properties(json_format.ParseDict(d, InputProperties()))",
    "module_properties_unpack": 'api.properties(**{"$fuchsia/git": {"trace": True}})',
    "proto_and_module_properties": (
        'api.properties(InputProperties(foo="bar"), **{"$recipe_engine/led": led})'
    ),
    "non_api_receiver": "self.m.properties(x=1)",
}

_REJECTED_PROPERTIES_CALLS = {
    "raw_kwargs": 'api.properties(foo="bar")',
    "variable_unpack": "api.properties(**props)",
    "empty_dict_unpack": "api.properties(**{})",
    "missing_dollar_prefix": 'api.properties(**{"fuchsia/git": {"trace": True}})',
    "mixed_positional_and_raw_kwarg": ("api.properties(InputProperties(a=1), extra=2)"),
    "mixed_dollar_and_raw_keys": 'api.properties(**{"$fuchsia/git": {}, "foo": 1})',
    "multiple_bad_kwargs": "api.properties(foo=1, bar=2)",
}


class TestCheckTestPropertiesArgs(unittest.TestCase):
    def _check(self, code: str) -> list[enforce_style_guide.Finding]:
        tree = ast.parse(code)
        return list(enforce_style_guide.check_test_properties_args(tree))

    def test_allowed(self) -> None:
        for name, code in _ALLOWED_PROPERTIES_CALLS.items():
            with self.subTest(name):
                self.assertEqual(self._check(code), [])

    def test_rejected(self) -> None:
        for name, code in _REJECTED_PROPERTIES_CALLS.items():
            with self.subTest(name):
                findings = self._check(code)
                self.assertEqual(
                    len(findings),
                    1,
                    f"expected 1 finding for {code!r}, got: {findings!r}",
                )


_RECIPE_HEADER = (
    "from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps\n"
    "@wrap_run_steps\n"
    "def RunSteps(api): pass\n"
)


class TestMainPropertiesScoping(unittest.TestCase):
    def _run_main(self, filename: str, content: str) -> list[dict]:
        with mock.patch("builtins.open", mock.mock_open(read_data=content)):
            with mock.patch("sys.argv", ["enforce_style_guide.py", filename]):
                stdout = io.StringIO()
                with redirect_stdout(stdout):
                    enforce_style_guide.main()
                return json.loads(stdout.getvalue())

    def test_recipes_file_without_properties_rejected(self) -> None:
        # In recipes/, check runs even without PROPERTIES declaration.
        findings = self._run_main(
            "recipes/foo.py", _RECIPE_HEADER + "api.properties(flag=True)"
        )
        self.assertEqual(len(findings), 1, f"got findings: {findings!r}")

    def test_recipes_file_with_properties_rejected(self) -> None:
        findings = self._run_main(
            "recipes/foo.py",
            _RECIPE_HEADER + "PROPERTIES = InputProperties\napi.properties(flag=True)",
        )
        self.assertEqual(len(findings), 1, f"got findings: {findings!r}")

    def test_recipe_module_test_without_properties_allowed(self) -> None:
        # In recipe_modules/*/tests/ without PROPERTIES, ad-hoc properties are allowed.
        self.assertEqual(
            self._run_main(
                "recipe_modules/foo/tests/full.py", "api.properties(flag=True)"
            ),
            [],
        )

    def test_recipe_module_test_with_properties_rejected(self) -> None:
        # In recipe_modules/*/tests/ with PROPERTIES, raw kwargs are rejected.
        findings = self._run_main(
            "recipe_modules/foo/tests/full.py",
            "PROPERTIES = InputProperties\napi.properties(flag=True)",
        )
        self.assertEqual(len(findings), 1, f"got findings: {findings!r}")


if __name__ == "__main__":
    unittest.main()
