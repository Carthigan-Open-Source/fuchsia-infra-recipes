#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import ast
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Ensure scripts directory is in sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cleanup_deps


class TestFindDepsVisitor(unittest.TestCase):
    def test_find_api_attributes(self) -> None:
        code = """
def RunSteps(api):
    api.step("test", ["echo"])
    self.m.git.checkout()
    self.api.buildbucket.build()
    self._api.raw_io.output()
    api.m.properties.get()
"""
        tree = ast.parse(code)
        usages = cleanup_deps.find_usages(tree)
        self.assertIn("git", usages)
        self.assertIn("buildbucket", usages)
        self.assertIn("raw_io", usages)
        self.assertIn("properties", usages)

    def test_ignore_engine_attributes(self) -> None:
        code = """
def GenTests(api):
    api.test("basic")
    api.step_data("step", api.raw_io.output("data"))
    api.expect_status("FAILURE")
    api.expect_exception("Error")
    api.post_check(lambda: True)
    api.post_process(lambda: True)
    api.override_step_data("step")
    api.empty_test_data()
    api.recipe_test_data()
    api.repo_resource("path")
    api.resource("path")
"""
        tree = ast.parse(code)
        usages = cleanup_deps.find_usages(tree)
        # raw_io should be detected, but engine internal helpers should not.
        self.assertEqual(usages, ["raw_io"])

    def test_ignore_type_checking_blocks(self) -> None:
        code = """
from typing import TYPE_CHECKING
import typing

if TYPE_CHECKING:
    api.unused_type_dep.call()

if typing.TYPE_CHECKING:
    api.another_unused_dep.call()

def RunSteps(api):
    api.used_dep.call()
"""
        tree = ast.parse(code)
        usages = cleanup_deps.find_usages(tree)
        self.assertEqual(usages, ["used_dep"])

    def test_recipe_modules_imports(self) -> None:
        code = """
import RECIPE_MODULES.fuchsia.git
from RECIPE_MODULES.fuchsia.build.api import BuildApi
# 2-part imports are used solely for type annotations and should be ignored as usages.
from RECIPE_MODULES.recipe_engine import file
"""
        tree = ast.parse(code)
        usages = cleanup_deps.find_usages(tree)
        # RECIPE_MODULES imports are always reported repo-qualified.
        self.assertIn("fuchsia/git", usages)
        self.assertNotIn("git", usages)
        self.assertIn("fuchsia/build", usages)
        self.assertNotIn("build", usages)
        self.assertNotIn("file", usages)
        self.assertNotIn("recipe_engine/file", usages)


class TestDataclassDeps(unittest.TestCase):
    def test_parse_dataclass_deps(self) -> None:
        content = """@dataclass
class DEPS(RecipeScriptApi):
    build: build.API
    git: git.API
"""
        lines = content.splitlines(keepends=True)
        tree = ast.parse(content)
        class_node = tree.body[0]
        self.assertIsInstance(class_node, ast.ClassDef)
        parsed = cleanup_deps.parse_dataclass_deps(class_node, lines)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.name, "DEPS")
        self.assertIn("build", parsed.fields)
        self.assertIn("git", parsed.fields)
        self.assertFalse(parsed.is_pass)

    def test_parse_dataclass_deps_empty_body(self) -> None:
        class_node = ast.ClassDef(
            name="EMPTY", bases=[], keywords=[], body=[], decorator_list=[]
        )
        self.assertIsNone(cleanup_deps.parse_dataclass_deps(class_node, []))

    def test_parse_dataclass_pass(self) -> None:
        content = """@dataclass
class DEPS(RecipeScriptApi):
    pass
"""
        lines = content.splitlines(keepends=True)
        tree = ast.parse(content)
        class_node = tree.body[0]
        self.assertIsInstance(class_node, ast.ClassDef)
        parsed = cleanup_deps.parse_dataclass_deps(class_node, lines)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertTrue(parsed.is_pass)
        self.assertEqual(parsed.fields, {})

    def test_get_new_body_filter_and_sort(self) -> None:
        deps = cleanup_deps.DataclassDeps(
            name="DEPS",
            class_lineno=2,
            body_start_line=3,
            body_end_line=4,
            fields={
                "git": "    git: git.API\n",
                "build": "    build: build.API\n",
            },
            is_pass=False,
        )
        # Sorts fields alphabetically
        new_body = deps.get_new_body({"build", "git"})
        self.assertEqual(new_body, "    build: build.API\n    git: git.API\n")

        # Filters out unused field
        new_body_filtered = deps.get_new_body({"git"})
        self.assertEqual(new_body_filtered, "    git: git.API\n")

        # Falls back to pass when empty
        new_body_empty = deps.get_new_body(set())
        self.assertEqual(new_body_empty, "    pass\n")

    def test_get_edit(self) -> None:
        lines = [
            "@dataclass\n",
            "class DEPS(RecipeScriptApi):\n",
            "    build: build.API\n",
            "    git: git.API\n",
        ]
        deps = cleanup_deps.DataclassDeps(
            name="DEPS",
            class_lineno=2,
            body_start_line=3,
            body_end_line=4,
            fields={
                "build": "    build: build.API\n",
                "git": "    git: git.API\n",
            },
            is_pass=False,
        )
        # When all used, no edit
        self.assertIsNone(deps.get_edit(lines, {"build", "git"}))

        # When build is unused, returns edit
        edit = deps.get_edit(lines, {"git"})
        self.assertIsNotNone(edit)
        assert edit is not None
        self.assertEqual(edit.start_line, 3)
        self.assertEqual(edit.end_line, 4)
        self.assertEqual(edit.replacement, "    git: git.API\n")


class TestAnalyzeRecipe(unittest.TestCase):
    def test_call_graph_separates_run_and_test_deps(self) -> None:
        content = """from dataclasses import dataclass
from recipe_engine.recipe_api import RecipeScriptApi
from recipe_engine.recipe_test_api import RecipeTestApi

@dataclass
class DEPS(RecipeScriptApi):
    build: build.API
    git: git.API
    unused_run: unused_run.API

@dataclass
class TEST_DEPS(RecipeTestApi):
    properties: properties.TEST_API
    unused_test: unused_test.TEST_API

def RunSteps(api: DEPS):
    api.git.checkout()
    run_helper(api)

def run_helper(api: DEPS):
    api.build.compile()

def GenTests(api: TEST_DEPS):
    test_helper(api)

def test_helper(api: TEST_DEPS):
    yield api.test("basic") + api.properties(key="val")
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            recipe_path = os.path.join(tmpdir, "my_recipe.py")
            with open(recipe_path, "w") as f:
                f.write(content)

            analyzed = cleanup_deps.analyze_recipe(recipe_path, "fuchsia")
            self.assertTrue(analyzed.has_deps)
            self.assertIn("git", analyzed.used_deps)
            self.assertIn("build", analyzed.used_deps)
            self.assertNotIn("unused_run", analyzed.used_deps)

            self.assertIn("properties", analyzed.used_test_deps)
            self.assertNotIn("unused_test", analyzed.used_test_deps)

            edits = analyzed.edits
            self.assertEqual(len(edits), 2)
            # Edits should be ordered with highest start_line first
            self.assertGreater(edits[0].start_line, edits[1].start_line)

            analyzed.rewrite()
            with open(recipe_path) as f:
                updated_content = f.read()

            self.assertIn("    build: build.API\n    git: git.API\n", updated_content)
            self.assertNotIn("unused_run", updated_content)
            self.assertIn("    properties: properties.TEST_API\n", updated_content)
            self.assertNotIn("unused_test", updated_content)

    def test_shared_helper_between_run_and_test(self) -> None:
        content = """from dataclasses import dataclass
from recipe_engine.recipe_api import RecipeScriptApi
from recipe_engine.recipe_test_api import RecipeTestApi

@dataclass
class DEPS(RecipeScriptApi):
    shared: shared.API

@dataclass
class TEST_DEPS(RecipeTestApi):
    shared: shared.TEST_API

def shared_helper(api):
    api.shared.do_work()

def RunSteps(api: DEPS):
    shared_helper(api)

def GenTests(api: TEST_DEPS):
    shared_helper(api)
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            recipe_path = os.path.join(tmpdir, "shared.py")
            with open(recipe_path, "w") as f:
                f.write(content)

            analyzed = cleanup_deps.analyze_recipe(recipe_path, "fuchsia")
            self.assertIn("shared", analyzed.used_deps)
            self.assertIn("shared", analyzed.used_test_deps)
            self.assertEqual(analyzed.edits, [])

    def test_unreachable_function_defaults_to_run_deps(self) -> None:
        content = """from dataclasses import dataclass
from recipe_engine.recipe_api import RecipeScriptApi

@dataclass
class DEPS(RecipeScriptApi):
    orphan: orphan.API

def orphan_func(api):
    api.orphan.action()

def RunSteps(api: DEPS):
    pass

def GenTests(api):
    pass
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            recipe_path = os.path.join(tmpdir, "orphan.py")
            with open(recipe_path, "w") as f:
                f.write(content)

            analyzed = cleanup_deps.analyze_recipe(recipe_path, "fuchsia")
            self.assertIn("orphan", analyzed.used_deps)
            self.assertEqual(analyzed.edits, [])

    def test_top_level_usage_in_run_deps(self) -> None:
        content = """from dataclasses import dataclass
from recipe_engine.recipe_api import RecipeScriptApi
import RECIPE_MODULES.fuchsia.global_mod

@dataclass
class DEPS(RecipeScriptApi):
    global_mod: global_mod.API

def RunSteps(api: DEPS):
    pass

def GenTests(api):
    pass
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            recipe_path = os.path.join(tmpdir, "global_usage.py")
            with open(recipe_path, "w") as f:
                f.write(content)

            analyzed = cleanup_deps.analyze_recipe(recipe_path, "fuchsia")
            self.assertIn("fuchsia/global_mod", analyzed.used_deps)
            # The field is matched by basename, so it isn't pruned.
            self.assertEqual(analyzed.edits, [])

    def test_dataclass_all_fields_unused_replaces_with_pass(self) -> None:
        content = """from dataclasses import dataclass
from recipe_engine.recipe_api import RecipeScriptApi

@dataclass
class DEPS(RecipeScriptApi):
    unused: unused.API

def RunSteps(api: DEPS):
    pass

def GenTests(api):
    pass
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            recipe_path = os.path.join(tmpdir, "empty_deps.py")
            with open(recipe_path, "w") as f:
                f.write(content)

            analyzed = cleanup_deps.analyze_recipe(recipe_path, "fuchsia")
            analyzed.rewrite()

            with open(recipe_path) as f:
                updated = f.read()

            self.assertIn("class DEPS(RecipeScriptApi):\n    pass\n", updated)

    def test_field_comments_preserved(self) -> None:
        content = """from dataclasses import dataclass
from recipe_engine.recipe_api import RecipeScriptApi

@dataclass
class DEPS(RecipeScriptApi):
    # Important comment about kept
    kept: kept.API
    # Unimportant comment
    unused: unused.API

def RunSteps(api: DEPS):
    api.kept.do()

def GenTests(api):
    pass
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            recipe_path = os.path.join(tmpdir, "comments.py")
            with open(recipe_path, "w") as f:
                f.write(content)

            analyzed = cleanup_deps.analyze_recipe(recipe_path, "fuchsia")
            analyzed.rewrite()

            with open(recipe_path) as f:
                updated = f.read()

            self.assertIn(
                "# Important comment about kept\n    kept: kept.API\n", updated
            )
            self.assertNotIn("Unimportant comment", updated)

    def test_recipe_without_deps_ignored(self) -> None:
        content = """def RunSteps(api):
    pass

def GenTests(api):
    pass
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            recipe_path = os.path.join(tmpdir, "no_deps.py")
            with open(recipe_path, "w") as f:
                f.write(content)

            analyzed = cleanup_deps.analyze_recipe(recipe_path, "fuchsia")
            self.assertFalse(analyzed.has_deps)
            self.assertEqual(analyzed.edits, [])


class TestLegacyDeps(unittest.TestCase):
    def test_legacy_deps_cleanup_and_add(self) -> None:
        content = """DEPS = [
    "fuchsia/unused",
    "fuchsia/used",
]

def RunSteps(api):
    api.used.do_something()
    api.missing.do_other()
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            recipe_path = os.path.join(tmpdir, "legacy.py")
            with open(recipe_path, "w") as f:
                f.write(content)

            analyzed = cleanup_deps.analyze_recipe(recipe_path, "fuchsia")
            analyzed.upstream_modules = {"upstream": {"missing"}}
            analyzed.rewrite()

            with open(recipe_path) as f:
                updated = f.read()

            self.assertNotIn("unused", updated)
            self.assertIn('    "fuchsia/used",\n', updated)
            self.assertIn('    "upstream/missing",\n', updated)

    def test_single_quote_style_preserved(self) -> None:
        content = """DEPS = [
    'fuchsia/first',
    'fuchsia/second',
]

def RunSteps(api):
    api.first.call()
    api.third.call()
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            recipe_path = os.path.join(tmpdir, "quotes.py")
            with open(recipe_path, "w") as f:
                f.write(content)

            analyzed = cleanup_deps.analyze_recipe(recipe_path, "fuchsia")
            analyzed.rewrite()

            with open(recipe_path) as f:
                updated = f.read()

            self.assertNotIn("second", updated)
            self.assertIn("    'fuchsia/first',\n", updated)
            self.assertIn("    'fuchsia/third',\n", updated)


class TestAnalyzeModule(unittest.TestCase):
    def test_analyze_module_basic(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            module_dir = os.path.join(tmpdir, "my_mod")
            os.makedirs(module_dir)
            with open(os.path.join(module_dir, "__init__.py"), "w") as f:
                f.write("""DEPS = [
    "fuchsia/helper_mod",
    "fuchsia/unused_mod",
]
""")
            with open(os.path.join(module_dir, "api.py"), "w") as f:
                f.write("""def my_method(self):
    self.m.helper_mod.run()
    self.m.my_mod.ignore_self()
""")
            # Create examples and tests dirs that should be ignored
            examples_dir = os.path.join(module_dir, "examples")
            os.makedirs(examples_dir)
            with open(os.path.join(examples_dir, "full.py"), "w") as f:
                f.write("def RunSteps(api):\n    api.unused_mod.run()\n")

            analyzed = cleanup_deps.analyze_module(module_dir, "fuchsia")
            self.assertIn("helper_mod", analyzed.used_deps)
            self.assertNotIn("unused_mod", analyzed.used_deps)
            # Self module name excluded
            self.assertNotIn("my_mod", analyzed.used_deps)

    def test_missing_init_file_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            module_dir = os.path.join(tmpdir, "no_init")
            os.makedirs(module_dir)
            with self.assertRaisesRegex(Exception, "has no __init__.py file"):
                cleanup_deps.analyze_module(module_dir, "fuchsia")


class TestFileWithDEPS(unittest.TestCase):
    def test_has_deps_false_for_regular_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "plain.py")
            with open(path, "w") as f:
                f.write("x = 1\n")
            fwd = cleanup_deps.FileWithDEPS(path, "fuchsia")
            self.assertFalse(fwd.has_deps)

    def test_diff_generation(self) -> None:
        content = """@dataclass
class DEPS(RecipeScriptApi):
    unused: unused.API
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "diff_test.py")
            with open(path, "w") as f:
                f.write(content)

            fwd = cleanup_deps.FileWithDEPS(path, "fuchsia")
            self.assertTrue(fwd.has_deps)
            diff = fwd.diff
            self.assertIn("-    unused: unused.API", diff)
            self.assertIn("+    pass", diff)


class TestFixImportsAndFormat(unittest.TestCase):
    @mock.patch("shutil.which", return_value=None)
    def test_ruff_not_found_does_not_crash(
        self,
        _mock_which: mock.MagicMock,
    ) -> None:
        cleanup_deps._fix_imports_and_format(["/nonexistent/path.py"], "/fake/cwd")

    @mock.patch("subprocess.run")
    @mock.patch("shutil.which", return_value="/mock/ruff")
    def test_ruff_called_when_present(
        self, _mock_which: mock.MagicMock, mock_run: mock.MagicMock
    ) -> None:
        cleanup_deps._fix_imports_and_format(["foo.py"], "/fake/cwd")
        self.assertEqual(mock_run.call_count, 2)
        mock_run.assert_any_call(
            ["/mock/ruff", "check", "--select=F401,I", "--fix", "foo.py"],
            cwd="/fake/cwd",
            check=False,
        )
        mock_run.assert_any_call(
            ["/mock/ruff", "format", "foo.py"],
            cwd="/fake/cwd",
            check=False,
        )


class TestMainIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cwd = self.tmpdir.name

        # Set up recipes.cfg
        config_dir = os.path.join(self.cwd, "infra", "config")
        os.makedirs(config_dir)
        with open(os.path.join(config_dir, "recipes.cfg"), "w") as f:
            json.dump({"repo_name": "fuchsia"}, f)

        # Set up recipes directory
        self.recipes_dir = os.path.join(self.cwd, "recipes")
        os.makedirs(self.recipes_dir)

        # Set up recipe_modules directory
        self.modules_dir = os.path.join(self.cwd, "recipe_modules")
        os.makedirs(self.modules_dir)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_main_check_passes_when_clean(self) -> None:
        recipe_path = os.path.join(self.recipes_dir, "clean.py")
        with open(recipe_path, "w") as f:
            f.write("""@dataclass
class DEPS(RecipeScriptApi):
    step: step.API

def RunSteps(api: DEPS):
    api.step("name", ["cmd"])

def GenTests(api):
    pass
""")

        with mock.patch("os.getcwd", return_value=self.cwd):
            with mock.patch("sys.argv", ["cleanup_deps.py", "--check"]):
                # Should finish without raising SystemExit
                cleanup_deps.main()

    def test_main_check_exits_when_dirty(self) -> None:
        recipe_path = os.path.join(self.recipes_dir, "dirty.py")
        with open(recipe_path, "w") as f:
            f.write("""@dataclass
class DEPS(RecipeScriptApi):
    step: step.API
    unused: unused.API

def RunSteps(api: DEPS):
    api.step("name", ["cmd"])

def GenTests(api):
    pass
""")

        with mock.patch("os.getcwd", return_value=self.cwd):
            with mock.patch("sys.argv", ["cleanup_deps.py", "--check"]):
                with self.assertRaises(SystemExit) as cm:
                    cleanup_deps.main()
                self.assertEqual(cm.exception.code, os.EX_DATAERR)

    def test_main_json_output(self) -> None:
        recipe_path = os.path.join(self.recipes_dir, "dirty.py")
        with open(recipe_path, "w") as f:
            f.write("""@dataclass
class DEPS(RecipeScriptApi):
    step: step.API
    unused: unused.API

def RunSteps(api: DEPS):
    api.step("name", ["cmd"])

def GenTests(api):
    pass
""")

        json_out = os.path.join(self.cwd, "output.json")
        with mock.patch("os.getcwd", return_value=self.cwd):
            with mock.patch(
                "sys.argv",
                ["cleanup_deps.py", "--check", "--json-output", json_out],
            ):
                with self.assertRaises(SystemExit):
                    cleanup_deps.main()

        with open(json_out) as f:
            data = json.load(f)

        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["path"], os.path.join("recipes", "dirty.py"))
        self.assertEqual(data[0]["replacement"], "    step: step.API\n")

    def test_main_json_output_stdout(self) -> None:
        recipe_path = os.path.join(self.recipes_dir, "dirty.py")
        with open(recipe_path, "w") as f:
            f.write("""@dataclass
class DEPS(RecipeScriptApi):
    step: step.API
    unused: unused.API

def RunSteps(api: DEPS):
    api.step("name", ["cmd"])

def GenTests(api):
    pass
""")

        stdout_capture = io.StringIO()
        with mock.patch("os.getcwd", return_value=self.cwd):
            with mock.patch("sys.stdout", stdout_capture):
                with mock.patch(
                    "sys.argv",
                    ["cleanup_deps.py", "--check", "--json-output", "-"],
                ):
                    with self.assertRaises(SystemExit):
                        cleanup_deps.main()

        data = json.loads(stdout_capture.getvalue())
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["path"], os.path.join("recipes", "dirty.py"))
        self.assertEqual(data[0]["replacement"], "    step: step.API\n")

    def test_main_rewrite_and_fix(self) -> None:
        recipe_path = os.path.join(self.recipes_dir, "rewrite.py")
        with open(recipe_path, "w") as f:
            f.write("""@dataclass
class DEPS(RecipeScriptApi):
    step: step.API
    unused: unused.API

def RunSteps(api: DEPS):
    api.step("name", ["cmd"])

def GenTests(api):
    pass
""")

        with mock.patch("os.getcwd", return_value=self.cwd):
            with mock.patch("sys.argv", ["cleanup_deps.py"]):
                cleanup_deps.main()

        with open(recipe_path) as f:
            content = f.read()

        self.assertNotIn("unused", content)
        self.assertIn("    step: step.API\n", content)

        # Now --check should pass
        with mock.patch("os.getcwd", return_value=self.cwd):
            with mock.patch("sys.argv", ["cleanup_deps.py", "--check"]):
                cleanup_deps.main()


if __name__ == "__main__":
    unittest.main()
