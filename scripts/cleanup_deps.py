#!/usr/bin/env python3
# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""
A script to clean up recipe DEPS and TEST_DEPS:
- Delete unused recipe and recipe module DEPS and TEST_DEPS. Whether a module is
  used is determined based on AST analysis.
- Ensure all legacy deps are prefixed with a repo name (e.g. "fuchsia").
- Sort all DEPS and TEST_DEPS entries alphabetically.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import warnings
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass
class Edit:
    """A line-oriented edit to a file.

    Replaces lines `start_line` through `end_line` (1-based, inclusive) with
    `replacement`. When `col` and `end_col` are both 1 (with
    `start_line == end_line`), inserts `replacement` immediately before
    `start_line` without replacing any existing lines.
    """

    start_line: int  # 1-based, inclusive
    end_line: int  # 1-based, inclusive
    replacement: str
    col: int | None = None
    end_col: int | None = None

    @property
    def is_insertion(self) -> bool:
        return self.col == 1 and self.end_col == 1 and self.start_line == self.end_line

    def to_dict(self) -> dict[str, int | str]:
        d: dict[str, int | str] = {
            "line": self.start_line,
            "end_line": self.end_line,
            "replacement": self.replacement,
        }
        if self.col is not None:
            d["col"] = self.col
        if self.end_col is not None:
            d["end_col"] = self.end_col
        return d


@dataclass(frozen=True)
class ModuleInfo:
    """A recipe module that can be depended upon."""

    repo: str
    has_test_api: bool


def _read_modules(recipes_root: str, repo: str, modules: dict[str, ModuleInfo]) -> None:
    modules_dir = os.path.join(recipes_root, "recipe_modules")
    if not os.path.isdir(modules_dir):
        return
    for name in os.listdir(modules_dir):
        module_dir = os.path.join(modules_dir, name)
        if not os.path.exists(os.path.join(module_dir, "api.py")):
            continue
        modules.setdefault(
            name,
            ModuleInfo(
                repo=repo,
                has_test_api=os.path.exists(os.path.join(module_dir, "test_api.py")),
            ),
        )


def find_modules(cwd: str, repo_name: str) -> dict[str, ModuleInfo]:
    """Maps module name to the repo that provides it.

    Modules in this repo take precedence over upstream modules of the same
    name, matching how the recipe engine resolves a bare `api.foo` reference
    once "<repo_name>/foo" is declared.
    """
    modules: dict[str, ModuleInfo] = {}
    _read_modules(cwd, repo_name, modules)

    recipe_deps_dir = os.path.join(cwd, ".recipe_deps")
    if not os.path.isdir(recipe_deps_dir):
        return modules

    for repo in sorted(os.listdir(recipe_deps_dir)):
        repo_dir = os.path.join(recipe_deps_dir, repo)
        config_path = os.path.join(repo_dir, "infra", "config", "recipes.cfg")
        if not os.path.exists(config_path):
            continue
        with open(config_path) as f:
            config = json.load(f)
        _read_modules(
            os.path.join(repo_dir, config.get("recipes_path", "")), repo, modules
        )

    return modules


class DataclassDeps:
    """Represents a dataclass DEPS or TEST_DEPS definition."""

    def __init__(
        self,
        name: str,
        start_lineno: int,
        body_start_line: int,
        body_end_line: int,
        fields: dict[str, str],
        is_pass: bool,
    ):
        self.name = name
        # First line of the definition, including any decorators.
        self.start_lineno = start_lineno
        self.body_start_line = body_start_line
        self.body_end_line = body_end_line
        self.fields = fields
        self.is_pass = is_pass

    def get_new_body(
        self, used_names: set[str], added_fields: dict[str, str] | None = None
    ) -> str:
        # Usages may be repo-qualified (e.g. "fuchsia/foo" for a RECIPE_MODULES
        # import) whereas dataclass field names never are.
        used_basenames = {u.split("/")[-1] for u in used_names}
        kept = {k: v for k, v in self.fields.items() if k in used_basenames}
        kept.update(added_fields or {})
        if not kept:
            return "    pass\n"
        return "".join(v for _, v in sorted(kept.items()))

    def get_edit(
        self,
        original_lines: Sequence[str],
        used_names: set[str],
        added_fields: dict[str, str] | None = None,
    ) -> Edit | None:
        new_body = self.get_new_body(used_names, added_fields)
        orig_body = "".join(
            original_lines[self.body_start_line - 1 : self.body_end_line]
        )
        if new_body != orig_body:
            return Edit(
                start_line=self.body_start_line,
                end_line=self.body_end_line,
                replacement=new_body,
            )
        return None


def parse_dataclass_deps(
    node: ast.ClassDef, lines: Sequence[str]
) -> DataclassDeps | None:
    if not node.body:
        return None

    # Decorator-inclusive, so that anything inserted above the class doesn't
    # land between the decorator and the `class` statement.
    start_lineno = min([node.lineno] + [d.lineno for d in node.decorator_list])
    # The class header may span multiple lines, e.g. if the base class list is
    # wrapped. Find the line containing the header's closing colon so fields and
    # their preceding comments aren't confused with the tail of the header.
    header_end = max(
        [node.lineno]
        + [b.end_lineno for b in node.bases if b.end_lineno]
        + [k.end_lineno for k in node.keywords if k.end_lineno]
    )
    while not lines[header_end - 1].split("#")[0].rstrip().endswith(":"):
        header_end += 1
    body_start_line = header_end + 1
    body_end_line = header_end

    fields: dict[str, str] = {}
    is_pass = False
    prev_end = header_end
    for item in node.body:
        assert item.end_lineno is not None
        item_text = "".join(lines[prev_end : item.end_lineno])
        prev_end = item.end_lineno
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            fields[item.target.id] = item_text
            body_end_line = item.end_lineno
        elif isinstance(item, ast.Pass):
            is_pass = True
            body_end_line = item.end_lineno

    return DataclassDeps(
        name=node.name,
        start_lineno=start_lineno,
        body_start_line=body_start_line,
        body_end_line=body_end_line,
        fields=fields,
        is_pass=is_pass,
    )


def _fix_imports_and_format(file_paths: Sequence[str], cwd: str) -> None:
    ruff_path = os.path.join(cwd, ".tools", "ruff")
    if not os.path.isfile(ruff_path) or not os.access(ruff_path, os.X_OK):
        ruff_path = shutil.which("ruff")
    if not ruff_path:
        return

    # F401 is unused imports and I is import sorting.
    subprocess.run(
        [ruff_path, "check", "--select=F401,I", "--fix", *file_paths],
        cwd=cwd,
        check=False,
    )

    subprocess.run(
        [ruff_path, "format", *file_paths],
        cwd=cwd,
        check=False,
    )


def main():
    parser = argparse.ArgumentParser(description="Sort and filter recipe DEPS")
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "Instead of writing changes, print diff to stdout and exit with retcode 1 "
            "if cleanup is needed."
        ),
    )
    parser.add_argument(
        "--json-output",
        type=str,
        help="Write a JSON list of per-file findings with edits to this file.",
    )
    args = parser.parse_args()

    cwd = os.getcwd()

    # Get the name of this recipes repo to append to any DEPS that don't
    # specify a repo.
    with open(os.path.join(cwd, "infra", "config", "recipes.cfg")) as f:
        cfg = json.load(f)
    repo_name = cfg["repo_name"]

    files_with_deps = []

    # Maps module name to the repo that provides it, so we can infer the source
    # repo for `api.foo` references that don't yet have an entry in DEPS.
    modules = find_modules(cwd, repo_name)

    recipes_dir = os.path.join(cwd, "recipes")
    modules_dir = os.path.join(cwd, "recipe_modules")
    for directory in [recipes_dir, modules_dir]:
        for subdir, _, files in os.walk(directory):
            for relpath in files:
                if relpath.startswith("."):
                    continue
                _, ext = os.path.splitext(relpath)
                if ext != ".py":
                    continue
                path = os.path.join(subdir, relpath)
                # __init__.py files are handled separately, since they contain
                # DEPS entries but usages of those deps may be in other files
                # in the directory.
                if relpath == "__init__.py":
                    continue
                recipe_file = analyze_recipe(path, repo_name)
                if recipe_file.has_deps:
                    files_with_deps.append(recipe_file)

    for relpath in os.listdir(modules_dir):
        if relpath.startswith("."):
            continue
        path = os.path.join(modules_dir, relpath)
        if os.path.exists(os.path.join(path, "api.py")):
            module_file = analyze_module(path, repo_name)
            if module_file.has_deps:
                files_with_deps.append(module_file)

    for f in files_with_deps:
        f.modules = modules

    files_to_fix = [f for f in files_with_deps if f.diff]
    for f in files_to_fix:
        if args.check:
            if not args.json_output:
                script_relpath = os.path.relpath(__file__, cwd)
                print(
                    f"Some recipe files' DEPS are malformatted.\nRun ./{script_relpath} to fix:\n"
                )
                print(f.diff)
        else:
            f.rewrite()

    if not args.check and files_to_fix:
        _fix_imports_and_format([f.path for f in files_to_fix], cwd)

    if args.json_output:
        j = []
        for f in files_to_fix:
            line, end_line = f.finding_span
            j.append(
                {
                    "path": os.path.relpath(f.path, cwd),
                    "line": line,
                    "end_line": end_line,
                    "edits": [edit.to_dict() for edit in reversed(f.edits)],
                }
            )
        if args.json_output == "-":
            print(json.dumps(j))
        else:
            with open(args.json_output, "w") as outfile:
                json.dump(j, outfile)

    if args.check and files_to_fix:
        sys.exit(os.EX_DATAERR)


class FileWithDEPS:
    def __init__(self, path: str, repo_name: str):
        """Read the file and its DEPS."""
        self.path = path
        self._repo_name = repo_name
        # Maps module name to the repo providing it. Set by the caller.
        self.modules: dict[str, ModuleInfo] = {}

        # To be updated by the caller after static analysis.
        self.used_deps: set[str] = set()
        self.used_test_deps: set[str] = set()

        self.dataclass_deps: DataclassDeps | None = None
        self.dataclass_test_deps: DataclassDeps | None = None

        # Legacy list-based DEPS mapping from full dep name (e.g. "fuchsia/foo")
        # to a list of lines for that dep.
        self.original_deps: dict[str, str] = {}
        self.original_lines: list[str] = []
        self._deps_start_line = -1
        self._deps_end_line = -1
        self._quote = '"'
        # Line number of the last top-level import, where any newly required
        # imports get inserted.
        self._last_import_line = -1

        with open(self.path) as f:
            self.original_lines = f.readlines()

        content = "".join(self.original_lines)
        try:
            tree = ast.parse(content, filename=self.path)
            for node in tree.body:
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    if node.end_lineno is not None:
                        self._last_import_line = max(
                            self._last_import_line, node.end_lineno
                        )
                elif isinstance(node, ast.ClassDef):
                    if node.name == "DEPS":
                        self.dataclass_deps = parse_dataclass_deps(
                            node, self.original_lines
                        )
                    elif node.name == "TEST_DEPS":
                        self.dataclass_test_deps = parse_dataclass_deps(
                            node, self.original_lines
                        )
        except Exception:
            pass

        # Legacy list-based DEPS = [
        single_quote_count = double_quote_count = 0
        current_dep_lines: list[str] = []

        for i, original_line in enumerate(self.original_lines):
            line = original_line.strip()
            if line == "DEPS = [":
                self._deps_start_line = i + 1
                continue
            elif self._deps_start_line == -1:
                continue
            elif line == "]":
                self._deps_end_line = i
                break

            if line.startswith("#"):
                current_dep_lines.append(original_line)
                continue

            match = re.search(
                r'(?P<quote>[\'|"])(?P<dep>\S+)(?P=quote),?\s*(?P<comment>\#.*)?$',
                line,
            )
            if not match:
                current_dep_lines.append(original_line)
                continue

            if match.group("quote") == "'":
                single_quote_count += 1
            elif match.group("quote") == '"':
                double_quote_count += 1

            dep = match.group("dep")

            dep_line = original_line
            # Prepend the recipe repo name (assumed to be repo_name) if it's
            # missing.
            if "/" not in dep:
                old_dep = dep
                dep = f"{self._repo_name}/{old_dep}"
                dep_line = dep_line.replace(old_dep, dep, 1)

            current_dep_lines.append(dep_line)
            self.original_deps[dep] = "".join(current_dep_lines)
            current_dep_lines = []

        if single_quote_count > double_quote_count:
            self._quote = "'"

    @property
    def has_deps(self) -> bool:
        return bool(
            self.dataclass_deps
            or self.dataclass_test_deps
            or self._deps_start_line != -1
        )

    @property
    def _deps_names(self) -> set[str]:
        """Names that should be retained in DEPS.

        If a file declares no TEST_DEPS, the recipe engine falls back to DEPS
        when running GenTests, so DEPS must also retain any dependencies that
        are only used by GenTests. This is always the case for legacy
        list-based DEPS, which have no TEST_DEPS equivalent.
        """
        if self.dataclass_test_deps:
            return self.used_deps
        return self.used_deps | self.used_test_deps

    @property
    @functools.lru_cache
    def new_deps_lines(self) -> list[str]:
        new_deps = {}
        used_deps = self._deps_names.copy()
        for dep, lines in self.original_deps.items():
            dep_basename = dep.split("/")[-1]
            if dep in used_deps or dep_basename in used_deps:
                new_deps[dep] = lines
                used_deps.difference_update({dep, dep_basename})

        # For any module reference that *doesn't* correspond to a declared dep,
        # add it to DEPS. This isn't absolutely necessary, but it's a nice
        # feature to automate the process of populating DEPS.
        for dep in used_deps:
            full_dep = dep
            if "/" not in dep:
                info = self.modules.get(dep)
                full_dep = f"{info.repo if info else self._repo_name}/{dep}"
            new_deps[full_dep] = f"    {self._quote}{full_dep}{self._quote},\n"

        return [text for _, text in sorted(new_deps.items())]

    def _fields_to_add(
        self,
        deps: DataclassDeps,
        used_names: set[str],
        annotation: str,
        new_imports: set[tuple[str, str]],
    ) -> dict[str, str]:
        """Builds dataclass fields for used modules that aren't declared yet.

        Records the imports those fields need in `new_imports` as (repo, name)
        pairs. Names that don't resolve to a known module are skipped, since
        they're more likely a false positive than a real missing dep.
        """
        # Prefer the repo from a repo-qualified usage (which comes from an
        # explicit RECIPE_MODULES import) over the module registry.
        repos = {}
        for name in used_names:
            if "/" in name:
                repo, _, basename = name.partition("/")
                repos[basename] = repo

        fields = {}
        for name in sorted({n.split("/")[-1] for n in used_names} - set(deps.fields)):
            repo = repos.get(name)
            if not repo:
                info = self.modules.get(name)
                # An unknown module can't be imported, and for TEST_DEPS the
                # module must actually provide a TEST_API.
                if not info or (annotation == "TEST_API" and not info.has_test_api):
                    continue
                repo = info.repo
            fields[name] = f"    {name}: {name}_module.{annotation}\n"
            new_imports.add((repo, name))

        return fields

    def _import_edit(self, new_imports: set[tuple[str, str]]) -> Edit | None:
        """Inserts imports for newly added deps.

        They're inserted as individual statements after the last existing
        import; ruff's isort pass merges them into the right import block.
        """
        additions = "".join(
            f"from RECIPE_MODULES.{repo} import {name} as {name}_module\n"
            for repo, name in sorted(new_imports)
        )
        if self._last_import_line != -1:
            # Insert immediately after the last import.
            insert_line = self._last_import_line + 1
            return Edit(
                start_line=insert_line,
                end_line=insert_line,
                col=1,
                end_col=1,
                replacement=additions,
            )
        deps = min(
            (d for d in (self.dataclass_deps, self.dataclass_test_deps) if d),
            key=lambda d: d.start_lineno,
            default=None,
        )
        if not deps:  # pragma: no cover
            return None
        # Insert just above the first DEPS class.
        return Edit(
            start_line=deps.start_lineno,
            end_line=deps.start_lineno,
            col=1,
            end_col=1,
            replacement=additions + "\n",
        )

    @property
    @functools.lru_cache
    def edits(self) -> list[Edit]:
        edits: list[Edit] = []
        new_imports: set[tuple[str, str]] = set()

        if self.dataclass_test_deps:
            edit = self.dataclass_test_deps.get_edit(
                self.original_lines,
                self.used_test_deps,
                self._fields_to_add(
                    self.dataclass_test_deps,
                    self.used_test_deps,
                    "TEST_API",
                    new_imports,
                ),
            )
            if edit:
                edits.append(edit)

        if self.dataclass_deps:
            edit = self.dataclass_deps.get_edit(
                self.original_lines,
                self._deps_names,
                self._fields_to_add(
                    self.dataclass_deps, self._deps_names, "API", new_imports
                ),
            )
            if edit:
                edits.append(edit)

        if new_imports:
            edit = self._import_edit(new_imports)
            if edit:
                edits.append(edit)

        if self._deps_start_line != -1:
            new_legacy = self.new_deps_lines
            orig_legacy = self.original_lines[
                self._deps_start_line : self._deps_end_line
            ]
            if new_legacy != orig_legacy:
                if self._deps_start_line == self._deps_end_line:
                    # Empty DEPS = [\n]\n block: insert before the closing `]`.
                    insert_line = self._deps_start_line + 1
                    edits.append(
                        Edit(
                            start_line=insert_line,
                            end_line=insert_line,
                            col=1,
                            end_col=1,
                            replacement="".join(new_legacy),
                        )
                    )
                else:
                    edits.append(
                        Edit(
                            start_line=self._deps_start_line + 1,
                            end_line=self._deps_end_line,
                            replacement="".join(new_legacy),
                        )
                    )

        # Sort from bottom to top so line numbers of earlier edits stay valid.
        edits.sort(key=lambda e: e.start_line, reverse=True)
        return edits

    @property
    def finding_span(self) -> tuple[int, int]:
        """Returns the primary 1-based (line, end_line) span for a shac finding.

        Anchors the finding on the DEPS (or TEST_DEPS) block rather than on an
        inserted import line.
        """
        non_insertion_edits = [e for e in reversed(self.edits) if not e.is_insertion]
        if non_insertion_edits:
            first = non_insertion_edits[0]
            return (first.start_line, first.end_line)
        if self._deps_start_line != -1:
            return (self._deps_start_line, self._deps_end_line + 1)
        first = self.edits[-1]
        return (first.start_line, first.end_line)

    @property
    @functools.lru_cache
    def new_lines(self) -> list[str]:
        """Returns a list of the lines of the file with formatting applied."""
        lines = self.original_lines[:]
        for edit in self.edits:
            new_edit_lines = edit.replacement.splitlines(keepends=True)
            if edit.is_insertion:
                lines[edit.start_line - 1 : edit.start_line - 1] = new_edit_lines
            else:
                lines[edit.start_line - 1 : edit.end_line] = new_edit_lines
        return lines

    @property
    @functools.lru_cache
    def diff(self) -> str:
        """Returns a git-style rendering of the diff that would be produced."""
        return "".join(
            difflib.unified_diff(
                self.original_lines, self.new_lines, "a/" + self.path, "b/" + self.path
            )
        ).rstrip()

    def rewrite(self) -> None:
        print(f"rewriting {os.path.relpath(self.path, os.getcwd())}")
        with open(self.path, "w") as f:
            f.writelines(self.new_lines)


def _parse(path: str) -> ast.Module:
    with open(path) as f:
        try:
            # Turn all warnings into errors. (No filtering arguments are supplied
            # so all warnings are matched.)
            warnings.filterwarnings("error")
            return ast.parse(f.read(), filename=path)
        finally:
            warnings.resetwarnings()


def analyze_recipe(path: str, repo_name: str) -> FileWithDEPS:
    """Check for unused DEPS in a recipe file.

    Args:
        path: The absolute path to the recipe Python file.
        repo_name: The name of the current recipes repo.
    """
    recipe_file = FileWithDEPS(path, repo_name)
    if not recipe_file.has_deps:
        return recipe_file

    tree = _parse(path)

    # Distinguish test functions from runtime functions via call graph analysis
    # from GenTests and RunSteps.
    funcs = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    call_graph: dict[str, set[str]] = {}
    for name, func_node in funcs.items():
        calls = set()
        # Match any reference to a top-level function rather than only direct
        # calls, since helpers are also passed around by reference, e.g. via
        # `functools.partial(helper, api)` or `api.post_check(helper)`.
        for n in ast.walk(func_node):
            if isinstance(n, ast.Name) and n.id in funcs:
                calls.add(n.id)
        call_graph[name] = calls

    def get_reach(start_node: str) -> set[str]:
        visited: set[str] = set()
        stack = [start_node] if start_node in funcs else []
        while stack:
            curr = stack.pop()
            if curr not in visited:
                visited.add(curr)
                for neighbor in call_graph.get(curr, set()):
                    if neighbor in funcs:
                        stack.append(neighbor)
        return visited

    test_reach = get_reach("GenTests")
    run_reach = get_reach("RunSteps")

    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name in ("DEPS", "TEST_DEPS"):
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name = node.name
            usages = find_usages(node)
            is_test = name in test_reach
            is_run = name in run_reach or not is_test

            if is_test:
                recipe_file.used_test_deps.update(usages)
            if is_run:
                recipe_file.used_deps.update(usages)
        else:
            # Top-level statements outside of functions (e.g. imports, global
            # variables, or helper classes) are evaluated at module load time for
            # recipe execution, so their dependencies belong in runtime DEPS.
            recipe_file.used_deps.update(find_usages(node))

    return recipe_file


def analyze_module(module_dir: str, repo_name: str) -> FileWithDEPS:
    """Check for unused DEPS in a recipe module's __init__.py file.

    Args:
        module_dir: The absolute path to the root of the recipe module.
        repo_name: The name of the current recipes repo.
    """
    # We'll search for matches of this regex in each of this module's files as
    # a heuristic for determining which dependencies the module uses.
    init_path = os.path.join(module_dir, "__init__.py")
    module_name = os.path.basename(module_dir)
    if not os.path.exists(init_path):
        raise Exception(f"recipe module {module_name} has no __init__.py file")
    init_file = FileWithDEPS(init_path, repo_name)
    if not init_file.has_deps:
        return init_file

    for subdir, subdirs, files in os.walk(module_dir, topdown=True):
        # The "examples" directory contains standalone recipes that don't
        # relate to the recipe module's DEPS and shouldn't be taken into
        # account when computing the recipe module's unused DEPS. Likewise, the
        # "resources" directory contains standalone scripts that don't use
        # recipe DEPS at all.
        if subdir == module_dir:
            for special_subdir in ["examples", "tests", "resources"]:
                if special_subdir in subdirs:
                    # Tell os.walk() not to enter this subdirectory.
                    subdirs.remove(special_subdir)

        for relpath in files:
            if relpath == "__init__.py":
                continue
            _, ext = os.path.splitext(relpath)
            if ext != ".py":
                continue
            path = os.path.join(subdir, relpath)

            tree = _parse(path)

            usages = set(find_usages(tree))
            usages.difference_update({module_name, f"{repo_name}/{module_name}"})
            init_file.used_deps.update(usages)

    return init_file


# RecipeApi / RecipeTestApi attributes that should be ignored because they are methods
# provided by the recipe engine internals, rather than imported modules.
_IGNORE_ATTRS = frozenset(
    (
        "empty_test_data",
        "expect_exception",
        "expect_status",
        "m",
        "override_step_data",
        "post_check",
        "post_process",
        "recipe_test_data",
        "repo_resource",
        "resource",
        "step_data",
        "test",
    )
)

# Potential references to a RecipeApi object that dependencies are attached to.
# TODO(olivernewman): Using `ast.dump()` is a hacky way to check for AST
# equality. Use `ast.unparse()` instead once Python 3.9 is everywhere.
_API_REFS = [
    ast.dump(ast.parse(r, mode="eval").body)
    for r in ("self.api", "self._api", "self.m", "api", "api.m")
]


class FindDepsVisitor(ast.NodeTransformer):
    """Visit all the nodes in the tree looking for recipe dep usages."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._deps: list[str] = []

    def accept(self, node: ast.AST) -> list[str]:
        self._deps = []
        self.visit(node)
        return self._deps

    def _is_type_checking(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id == "TYPE_CHECKING"

        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            return node.value.id == "typing" and node.attr == "TYPE_CHECKING"

        return False

    def visit_If(self, node: ast.If) -> ast.AST:
        """Delete the body from the tree if the condition is "TYPE_CHECKING".

        The "typing.TYPE_CHECKING" constant is always False at runtime (but static
        analyzers may make it True). If it's always False at runtime, then any nested
        nodes that would otherwise be interpreted as deps aren't really dependencies
        that the recipe engine or recipe testing needs to know about, so they can be
        ignored. Do that by removing the body of the if statement before the visitor
        recurses.
        """
        if self._is_type_checking(node.test):
            node.body = [ast.Pass()]

        return self.generic_visit(node)

    def _handle_import_parts(self, parts: Sequence[str]) -> None:
        if parts[0] == "RECIPE_MODULES" and len(parts) >= 3:
            self._deps.append(f"{parts[1]}/{parts[2]}")

    def visit_Import(self, node: ast.Import) -> ast.AST:
        """Find explicit RECIPE_MODULES imports."""
        for alias in node.names:
            self._handle_import_parts(alias.name.split("."))
        return self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.AST:
        """Find explicit RECIPE_MODULES imports."""
        if node.module:
            self._handle_import_parts(node.module.split("."))
        return self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        """Find deps that look like "api.file" or "self.m.file"."""
        if (
            ast.dump(node.value) in _API_REFS
            and node.attr not in _IGNORE_ATTRS
            and re.match(r"[a-z][_a-z]*", node.attr)
        ):
            self._deps.append(node.attr)

        return self.generic_visit(node)


def find_usages(tree: ast.AST) -> list[str]:
    """Given an AST of a Python file, find all recipe dep usages.

    Scans the AST for references like `api.foo.func()`, `self.m.foo.func()`, and
    `from RECIPE_MODULES.repo.foo.api import bar`.

    Returns a sequence of module names. Modules accessed via `import
    RECIPE_MODULES.repo.foo` imports will be of the form "repo/foo" because the
    repository can be resolved, whereas modules accessed via `api.foo` will
    correspond to returned values of the form "foo", since the source module
    can't be determined definitively.
    """

    find_deps_visitor = FindDepsVisitor()
    return find_deps_visitor.accept(tree)


if __name__ == "__main__":
    main()
