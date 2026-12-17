#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import ast
import io
import json
import os
import re
import shutil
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
            start_lineno=2,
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
            start_lineno=2,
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


class TestAddMissingDeps(unittest.TestCase):
    """Tests for re-adding deps that are used but not declared."""

    MODULES = {
        "local": cleanup_deps.ModuleInfo(repo="fuchsia", has_test_api=True),
        "buildbucket": cleanup_deps.ModuleInfo(repo="recipe_engine", has_test_api=True),
        "no_test_api": cleanup_deps.ModuleInfo(repo="fuchsia", has_test_api=False),
    }

    def rewrite(self, content: str) -> str:
        with tempfile.TemporaryDirectory() as tmpdir:
            recipe_path = os.path.join(tmpdir, "recipe.py")
            with open(recipe_path, "w") as f:
                f.write(content)

            analyzed = cleanup_deps.analyze_recipe(recipe_path, "fuchsia")
            analyzed.modules = self.MODULES
            for edit in analyzed.edits:
                self.assertGreaterEqual(edit.end_line, edit.start_line)
            analyzed.rewrite()

            with open(recipe_path) as f:
                return f.read()

    def test_adds_field_and_import(self) -> None:
        updated = self.rewrite("""from dataclasses import dataclass
from recipe_engine.recipe_api import RecipeScriptApi

@dataclass
class DEPS(RecipeScriptApi):
    local: local_module.API

def RunSteps(api: DEPS):
    api.local.do()
    api.buildbucket.build
""")
        self.assertIn(
            "from RECIPE_MODULES.recipe_engine import buildbucket as buildbucket_module",
            updated,
        )
        self.assertIn("    buildbucket: buildbucket_module.API\n", updated)
        # Existing fields are left alone, and fields stay sorted.
        self.assertIn(
            "    buildbucket: buildbucket_module.API\n    local: local_module.API\n",
            updated,
        )

    def test_adds_field_to_test_deps(self) -> None:
        updated = self.rewrite("""from dataclasses import dataclass
from recipe_engine.recipe_api import RecipeScriptApi
from recipe_engine.recipe_test_api import RecipeTestApi

@dataclass
class DEPS(RecipeScriptApi):
    local: local_module.API

@dataclass
class TEST_DEPS(RecipeTestApi):
    pass

def RunSteps(api: DEPS):
    api.local.do()

def GenTests(api: TEST_DEPS):
    yield api.buildbucket.ci_build()
""")
        self.assertIn("    buildbucket: buildbucket_module.TEST_API\n", updated)
        # The TEST_DEPS-only module isn't added to DEPS.
        self.assertNotIn("buildbucket: buildbucket_module.API\n", updated)
        self.assertIn(
            "from RECIPE_MODULES.recipe_engine import buildbucket as buildbucket_module",
            updated,
        )

    def test_repo_qualified_usage_wins_over_registry(self) -> None:
        # The registry says "local" comes from fuchsia, but an explicit
        # RECIPE_MODULES import of another repo's module of the same name
        # should take precedence.
        updated = self.rewrite("""from dataclasses import dataclass
from recipe_engine.recipe_api import RecipeScriptApi

from RECIPE_MODULES.other.local.api import helper

@dataclass
class DEPS(RecipeScriptApi):
    pass

def RunSteps(api: DEPS):
    helper()
""")
        self.assertIn("from RECIPE_MODULES.other import local as local_module", updated)
        self.assertIn("    local: local_module.API\n", updated)

    def test_unknown_module_not_added(self) -> None:
        # `api.props` is more likely a false positive than a real module, so
        # don't invent an import for it.
        updated = self.rewrite("""from dataclasses import dataclass
from recipe_engine.recipe_api import RecipeScriptApi

@dataclass
class DEPS(RecipeScriptApi):
    local: local_module.API

def RunSteps(api: DEPS):
    api.local.do()
    api.not_a_module.do()
""")
        self.assertNotIn("not_a_module: ", updated)
        self.assertNotIn("import not_a_module", updated)

    def test_module_without_test_api_not_added_to_test_deps(self) -> None:
        updated = self.rewrite("""from dataclasses import dataclass
from recipe_engine.recipe_api import RecipeScriptApi
from recipe_engine.recipe_test_api import RecipeTestApi

@dataclass
class DEPS(RecipeScriptApi):
    pass

@dataclass
class TEST_DEPS(RecipeTestApi):
    pass

def RunSteps(api: DEPS):
    pass

def GenTests(api: TEST_DEPS):
    api.no_test_api.do()
""")
        self.assertNotIn("no_test_api: ", updated)
        self.assertNotIn("import no_test_api", updated)

    def test_replaces_pass_body(self) -> None:
        updated = self.rewrite("""from dataclasses import dataclass
from recipe_engine.recipe_api import RecipeScriptApi

@dataclass
class DEPS(RecipeScriptApi):
    pass

def RunSteps(api: DEPS):
    api.local.do()
""")
        self.assertIn(
            "class DEPS(RecipeScriptApi):\n    local: local_module.API\n", updated
        )
        self.assertNotIn("    pass\n\ndef RunSteps", updated)

    def test_import_added_when_file_has_no_imports(self) -> None:
        updated = self.rewrite("""@dataclass
class DEPS(RecipeScriptApi):
    pass

def RunSteps(api: DEPS):
    api.local.do()
""")
        self.assertTrue(
            updated.startswith(
                "from RECIPE_MODULES.fuchsia import local as local_module\n\n"
                "@dataclass\n"
            ),
            updated,
        )

    def test_import_edit_is_pure_insertion(self) -> None:
        content = """from dataclasses import dataclass
from recipe_engine.recipe_api import RecipeScriptApi

@dataclass
class DEPS(RecipeScriptApi):
    pass

def RunSteps(api: DEPS):
    api.local.do()
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            recipe_path = os.path.join(tmpdir, "recipe.py")
            with open(recipe_path, "w") as f:
                f.write(content)

            analyzed = cleanup_deps.analyze_recipe(recipe_path, "fuchsia")
            analyzed.modules = self.MODULES

            # Edits are ordered bottom-to-top: DEPS replacement then pure
            # insertion right after the last import (line 3, col 1..1).
            self.assertEqual(
                analyzed.edits,
                [
                    cleanup_deps.Edit(
                        start_line=6,
                        end_line=6,
                        replacement="    local: local_module.API\n",
                    ),
                    cleanup_deps.Edit(
                        start_line=3,
                        end_line=3,
                        col=1,
                        end_col=1,
                        replacement="from RECIPE_MODULES.fuchsia import local as local_module\n",
                    ),
                ],
            )
            self.assertEqual(analyzed.finding_span, (6, 6))


class TestLegacyDeps(unittest.TestCase):
    def test_legacy_deps_empty_block_adds_dep_as_insertion(self) -> None:
        content = """DEPS = [
]

def RunSteps(api):
    api.used.do_something()
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            recipe_path = os.path.join(tmpdir, "empty_legacy.py")
            with open(recipe_path, "w") as f:
                f.write(content)

            analyzed = cleanup_deps.analyze_recipe(recipe_path, "fuchsia")
            self.assertEqual(
                analyzed.edits,
                [
                    cleanup_deps.Edit(
                        start_line=2,
                        end_line=2,
                        col=1,
                        end_col=1,
                        replacement='    "fuchsia/used",\n',
                    ),
                ],
            )
            self.assertEqual(analyzed.finding_span, (1, 2))

            analyzed.rewrite()
            with open(recipe_path) as f:
                self.assertEqual(
                    f.read(),
                    """DEPS = [
    "fuchsia/used",
]

def RunSteps(api):
    api.used.do_something()
""",
                )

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
            analyzed.modules = {
                "missing": cleanup_deps.ModuleInfo(repo="upstream", has_test_api=False)
            }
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

        self.assertEqual(
            data,
            [
                {
                    "path": os.path.join("recipes", "dirty.py"),
                    "line": 3,
                    "end_line": 4,
                    "edits": [
                        {
                            "line": 3,
                            "end_line": 4,
                            "replacement": "    step: step.API\n",
                        }
                    ],
                }
            ],
        )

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
        self.assertEqual(
            data,
            [
                {
                    "path": os.path.join("recipes", "dirty.py"),
                    "line": 3,
                    "end_line": 4,
                    "edits": [
                        {
                            "line": 3,
                            "end_line": 4,
                            "replacement": "    step: step.API\n",
                        }
                    ],
                }
            ],
        )

    def test_main_json_output_combines_edits_per_file(self) -> None:
        step_dir = os.path.join(self.modules_dir, "step")
        os.makedirs(step_dir)
        for name in ("__init__.py", "api.py", "test_api.py"):
            with open(os.path.join(step_dir, name), "w") as f:
                f.write("")

        recipe_path = os.path.join(self.recipes_dir, "multi.py")
        with open(recipe_path, "w") as f:
            f.write("""from dataclasses import dataclass
from recipe_engine import recipe_api, recipe_test_api


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    pass


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    pass


def RunSteps(api: DEPS):
    api.step("name", ["cmd"])


def GenTests(api: TEST_DEPS):
    yield api.test("basic") + api.step.empty()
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
        self.assertEqual(
            data,
            [
                {
                    "path": os.path.join("recipes", "multi.py"),
                    "line": 7,
                    "end_line": 7,
                    "edits": [
                        {
                            "line": 3,
                            "col": 1,
                            "end_line": 3,
                            "end_col": 1,
                            "replacement": "from RECIPE_MODULES.fuchsia import step as step_module\n",
                        },
                        {
                            "line": 7,
                            "end_line": 7,
                            "replacement": "    step: step_module.API\n",
                        },
                        {
                            "line": 12,
                            "end_line": 12,
                            "replacement": "    step: step_module.TEST_API\n",
                        },
                    ],
                }
            ],
        )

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


REPO_ROOT = Path(__file__).resolve().parent.parent


def strip_deps(content: str) -> str:
    """Deletes every dataclass DEPS field and every `as <name>_module` import.

    The inverse of what cleanup_deps.py is supposed to do, so that running the
    script on the result should reproduce `content` exactly.
    """
    lines = content.splitlines(keepends=True)

    # Line ranges of the DEPS/TEST_DEPS bodies, to be replaced with `pass`.
    bodies = []
    for node in ast.parse(content).body:
        if not isinstance(node, ast.ClassDef) or node.name not in ("DEPS", "TEST_DEPS"):
            continue
        deps = cleanup_deps.parse_dataclass_deps(node, lines)
        if deps and deps.fields:
            bodies.append((deps.body_start_line, deps.body_end_line))

    kept = []
    for lineno, line in enumerate(lines, start=1):
        body = next((b for b in bodies if b[0] <= lineno <= b[1]), None)
        if body:
            # Collapse the whole body down to a single `pass`.
            if lineno == body[0]:
                kept.append("    pass\n")
            continue
        # A member of a parenthesized `from RECIPE_MODULES.<repo> import (...)`
        # block, or a standalone import of the same shape.
        if re.fullmatch(r"\s*\w+ as \w+_module,?\n", line):
            continue
        if re.fullmatch(
            r"from RECIPE_MODULES\.[\w.]+ import \w+ as \w+_module\n", line
        ):
            continue
        kept.append(line)

    # Drop import blocks that are now empty, which would be a syntax error.
    return re.sub(r"from RECIPE_MODULES\.[\w.]+ import \(\n\)\n", "", "".join(kept))


class TestRoundTrip(unittest.TestCase):
    """Deleting deps and their imports, then rerunning, restores the original.

    This exercises the full pipeline including the ruff pass, which is what
    merges newly inserted single-line imports into the existing parenthesized
    per-repo blocks.
    """

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.cwd = self.tmpdir.name

        config_dir = os.path.join(self.cwd, "infra", "config")
        os.makedirs(config_dir)
        with open(os.path.join(config_dir, "recipes.cfg"), "w") as f:
            json.dump({"repo_name": "fuchsia"}, f)

        # Reuse the real ruff config, since `combine-as-imports` and the
        # custom isort sections determine how inserted imports get merged.
        shutil.copyfile(
            REPO_ROOT / "pyproject.toml", os.path.join(self.cwd, "pyproject.toml")
        )
        tools_dir = REPO_ROOT / ".tools"
        if tools_dir.is_dir():
            os.symlink(tools_dir, os.path.join(self.cwd, ".tools"))

        self.recipes_dir = os.path.join(self.cwd, "recipes")
        os.makedirs(self.recipes_dir)
        self.modules_dir = os.path.join(self.cwd, "recipe_modules")
        os.makedirs(self.modules_dir)

    def add_module(self, repo: str, name: str, has_test_api: bool = True) -> None:
        """Creates a stub module so it shows up in the module registry."""
        if repo == "fuchsia":
            module_dir = os.path.join(self.modules_dir, name)
        else:
            repo_root = os.path.join(self.cwd, ".recipe_deps", repo)
            config_dir = os.path.join(repo_root, "infra", "config")
            os.makedirs(config_dir, exist_ok=True)
            with open(os.path.join(config_dir, "recipes.cfg"), "w") as f:
                json.dump({"repo_name": repo}, f)
            module_dir = os.path.join(repo_root, "recipe_modules", name)
        os.makedirs(module_dir, exist_ok=True)
        names = ["__init__.py", "api.py"] + (["test_api.py"] if has_test_api else [])
        for filename in names:
            with open(os.path.join(module_dir, filename), "w") as f:
                f.write("")

    def run_main(self) -> None:
        with mock.patch("os.getcwd", return_value=self.cwd):
            with mock.patch("sys.argv", ["cleanup_deps.py"]):
                cleanup_deps.main()

    def assert_round_trips(self, paths: dict[str, str]) -> None:
        """Strips deps from each path, reruns the script, and compares."""
        for path, original in paths.items():
            with open(path, "w") as f:
                f.write(strip_deps(original))
            self.assertNotEqual(
                strip_deps(original), original, f"{path} has no deps to strip"
            )

        self.run_main()

        for path, original in paths.items():
            with open(path) as f:
                self.assertEqual(f.read(), original, os.path.basename(path))

    def test_findings_have_valid_line_ranges(self) -> None:
        """Each file emits one finding with valid line ranges and pure insertions."""
        self.add_module("recipe_engine", "step")

        path = os.path.join(self.recipes_dir, "missing.py")
        with open(path, "w") as f:
            f.write("""from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    pass


def RunSteps(api: DEPS):
    api.step("name", ["cmd"])
""")

        stdout = io.StringIO()
        with mock.patch("os.getcwd", return_value=self.cwd):
            with mock.patch("sys.stdout", stdout):
                with mock.patch(
                    "sys.argv",
                    ["cleanup_deps.py", "--check", "--json-output", "-"],
                ):
                    with self.assertRaises(SystemExit):
                        cleanup_deps.main()

        findings = json.loads(stdout.getvalue())
        # One finding for the file, containing both the import insertion and
        # the added DEPS field.
        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertGreaterEqual(finding["end_line"], finding["line"], finding)
        self.assertEqual(
            finding["edits"],
            [
                {
                    "line": 6,
                    "col": 1,
                    "end_line": 6,
                    "end_col": 1,
                    "replacement": "from RECIPE_MODULES.recipe_engine import step as step_module\n",
                },
                {
                    "line": 10,
                    "end_line": 10,
                    "replacement": "    step: step_module.API\n",
                },
            ],
        )

    def test_synthetic_recipe(self) -> None:
        for name in ("bigquery", "raw_result"):
            self.add_module("fuchsia", name)
        for name in ("file", "json", "step"):
            self.add_module("recipe_engine", name)
        self.add_module("recipe_engine", "properties")

        content = '''# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""A recipe."""

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    bigquery as bigquery_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.recipe_engine import (
    file as file_module,
    json as json_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    bigquery: bigquery_module.API
    file: file_module.API
    json: json_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    json: json_module.TEST_API
    properties: properties_module.TEST_API


def RunSteps(api: DEPS):
    api.bigquery.query()
    api.file.read_text()
    api.json.dumps({})
    api.raw_result.fail()
    api.step("name", ["cmd"])


def GenTests(api: TEST_DEPS):
    yield api.test("basic") + api.properties() + api.json.output({})
'''
        path = os.path.join(self.recipes_dir, "synthetic.py")
        with open(path, "w") as f:
            f.write(content)

        self.assert_round_trips({path: content})

    @unittest.skipUnless(
        (REPO_ROOT / ".recipe_deps").is_dir(),
        ".recipe_deps has not been bootstrapped",
    )
    def test_real_files(self) -> None:
        # Use the real module registry rather than stubbing out every module
        # these files depend on.
        modules = cleanup_deps.find_modules(str(REPO_ROOT), "fuchsia")

        originals = {}
        for relpath in ("recipes/bad_devices.py", "recipes/cobalt.py"):
            dest = os.path.join(self.cwd, relpath)
            shutil.copyfile(REPO_ROOT / relpath, dest)
            with open(dest) as f:
                originals[dest] = f.read()

        # A module, whose DEPS live in __init__.py while the usages are in
        # sibling files.
        shutil.copytree(
            REPO_ROOT / "recipe_modules" / "bqupload",
            os.path.join(self.modules_dir, "bqupload"),
        )
        init_path = os.path.join(self.modules_dir, "bqupload", "__init__.py")
        with open(init_path) as f:
            originals[init_path] = f.read()

        with mock.patch.object(cleanup_deps, "find_modules", return_value=modules):
            self.assert_round_trips(originals)


if __name__ == "__main__":
    unittest.main()
