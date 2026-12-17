# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Tests for the checks in //shac.star."""

load("//shac.star", "check_deps", "copyright", "ruff_lint")

def _diag(filepath, code, message, start, end, fix = None):
    """Returns a diagnostic in ruff's JSON output format."""
    return {
        "code": code,
        "message": message,
        "filename": "%s/%s" % (testing.root, filepath),
        "location": {"row": start[0], "column": start[1]},
        "end_location": {"row": end[0], "column": end[1]},
        "fix": fix,
    }

def _fix(edits, applicability = "safe"):
    """Returns a fix in ruff's JSON output format from (content, start, end) edits."""
    return {
        "applicability": applicability,
        "message": "Fix it",
        "edits": [
            {
                "content": content,
                "location": {"row": start[0], "column": start[1]},
                "end_location": {"row": end[0], "column": end[1]},
            }
            for content, start, end in edits
        ],
    }

def _run_ruff(files, diagnostics):
    """Runs ruff_lint with mocked tool installation and ruff diagnostics."""
    return testing.run(
        ruff_lint,
        files = files,
        exec_mocks = [
            testing.exec_mock(
                cmd = [testing.root + "/scripts/install-shac-tools.sh", testing.any_args],
            ),
            testing.exec_mock(
                cmd = [testing.any_args, "check", "--output-format", "json", "--show-fixes", testing.any_args],
                stdout = json.encode(diagnostics),
                retcode = 1 if diagnostics else 0,
            ),
        ],
    )

def test_ruff_lint_displaced_single_edit():
    """Diagnostic span stays at ruff's finding location while the edit applies elsewhere."""
    res = _run_ruff(
        {"foo.py": "import os\nimport sys\n\nprint(sys.argv)\n"},
        [_diag(
            "foo.py",
            "F401",
            "`os` imported but unused",
            (1, 8),
            (1, 10),
            fix = _fix([("", (1, 1), (2, 1))]),
        )],
    )
    asserts.eq(res.findings, (
        testing.finding(
            filepath = "foo.py",
            level = "error",
            message = "F401: `os` imported but unused",
            line = 1,
            col = 8,
            end_line = 1,
            end_col = 10,
            edits = [shac.edit("", line = 1, col = 1, end_line = 2, end_col = 1)],
        ),
    ))
    asserts.eq(res.files["foo.py"], "import sys\n\nprint(sys.argv)\n")

def test_ruff_lint_multi_edit():
    """Safe multi-edit fixes across distant lines apply atomically."""
    original = (
        "from __future__ import annotations\n" +
        "from datetime import datetime, timezone\n" +
        "\n" +
        "def f():\n" +
        "    return datetime.now(timezone.utc)\n"
    )
    res = _run_ruff(
        {"foo.py": original},
        [
            _diag(
                "foo.py",
                "UP017",
                "Use `datetime.UTC` alias",
                (5, 25),
                (5, 37),
                fix = _fix([
                    ("from datetime import datetime, timezone, UTC", (2, 1), (2, 40)),
                    ("UTC", (5, 25), (5, 37)),
                ]),
            ),
        ],
    )
    asserts.eq(res.findings, (
        testing.finding(
            filepath = "foo.py",
            level = "error",
            message = "UP017: Use `datetime.UTC` alias",
            line = 5,
            col = 25,
            end_line = 5,
            end_col = 37,
            edits = [
                shac.edit(
                    "from datetime import datetime, timezone, UTC",
                    line = 2,
                    col = 1,
                    end_line = 2,
                    end_col = 40,
                ),
                shac.edit("UTC", line = 5, col = 25, end_line = 5, end_col = 37),
            ],
        ),
    ))
    asserts.eq(
        res.files["foo.py"],
        "from __future__ import annotations\n" +
        "from datetime import datetime, timezone, UTC\n" +
        "\n" +
        "def f():\n" +
        "    return datetime.now(UTC)\n",
    )

def test_ruff_lint_multibyte_columns():
    """Ruff's character columns are converted to shac's UTF-8 byte columns for findings and edits."""
    original = (
        "from datetime import datetime, timezone\n" +
        'x = "\u00e9\U0001f600"; y = datetime.now(timezone.utc)\n'
    )
    res = _run_ruff(
        {"foo.py": original},
        [_diag(
            "foo.py",
            "UP017",
            "Use `datetime.UTC` alias",
            (2, 28),
            (2, 40),
            fix = _fix([
                ("from datetime import datetime, timezone, UTC", (1, 1), (1, 40)),
                ("UTC", (2, 28), (2, 40)),
            ]),
        )],
    )

    # "\u00e9" is 2 UTF-8 bytes (+1) and "\U0001f600" is 4 UTF-8 bytes (+3),
    # so character columns after them shift by +4 bytes.
    asserts.eq(res.findings, (
        testing.finding(
            filepath = "foo.py",
            level = "error",
            message = "UP017: Use `datetime.UTC` alias",
            line = 2,
            col = 32,
            end_line = 2,
            end_col = 44,
            edits = [
                shac.edit(
                    "from datetime import datetime, timezone, UTC",
                    line = 1,
                    col = 1,
                    end_line = 1,
                    end_col = 40,
                ),
                shac.edit("UTC", line = 2, col = 32, end_line = 2, end_col = 44),
            ],
        ),
    ))
    asserts.eq(
        res.files["foo.py"],
        "from datetime import datetime, timezone, UTC\n" +
        'x = "\u00e9\U0001f600"; y = datetime.now(UTC)\n',
    )

def test_ruff_lint_skips_non_safe_fixes():
    """Findings without safe fixes (none, unsafe, displayonly) emit no edits."""
    original = (
        "import subprocess\n" +
        "x = 1\n" +
        'subprocess.run(["echo"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)\n' +
        "print(undefined_name)\n"
    )
    res = _run_ruff(
        {"foo.py": original},
        [
            _diag("foo.py", "F821", "Undefined name `undefined_name`", (4, 7), (4, 21)),
            _diag(
                "foo.py",
                "F841",
                "Local variable `x` is assigned to but never used",
                (2, 1),
                (2, 2),
                fix = _fix([("", (2, 1), (3, 1))], applicability = "unsafe"),
            ),
            _diag(
                "foo.py",
                "UP022",
                "Prefer `capture_output` over sending `stdout` and `stderr` to `PIPE`",
                (3, 1),
                (3, 73),
                fix = _fix(
                    [
                        ("capture_output=True", (3, 26), (3, 48)),
                        ("", (3, 48), (3, 72)),
                    ],
                    applicability = "unsafe",
                ),
            ),
            _diag(
                "foo.py",
                "F999",
                "Display-only suggestion",
                (4, 1),
                (4, 6),
                fix = _fix([("log", (4, 1), (4, 6))], applicability = "displayonly"),
            ),
        ],
    )
    asserts.eq(
        [(f.line, f.col, f.edits) for f in res.findings],
        [(4, 7, ()), (2, 1, ()), (3, 1, ()), (4, 1, ())],
    )
    asserts.eq(res.files["foo.py"], original)

def test_ruff_lint_skips_non_python_and_recipes_py():
    """ruff is not invoked when no eligible Python files are affected."""
    res = testing.run(
        ruff_lint,
        files = {"foo.txt": "hello\n", "recipes.py": "import os\n"},
        exec_mocks = [
            testing.exec_mock(
                cmd = [testing.root + "/scripts/install-shac-tools.sh", testing.any_args],
            ),
        ],
    )
    asserts.eq(res.findings, ())

def _run_check_deps(files, findings_json):
    """Runs check_deps with mocked cleanup_deps.py JSON output."""
    return testing.run(
        check_deps,
        files = files,
        exec_mocks = [
            testing.exec_mock(
                cmd = ["python3", "scripts/cleanup_deps.py", "--check", "--json-output", "-"],
                stdout = json.encode(findings_json),
                retcode = 65 if findings_json else 0,
            ),
        ],
    )

def test_check_deps_multi_edit():
    """check_deps emits one finding per file whose edits apply atomically."""
    original = (
        "from dataclasses import dataclass\n" +
        "from recipe_engine import recipe_api, recipe_test_api\n" +
        "\n" +
        "\n" +
        "@dataclass\n" +
        "class DEPS(recipe_api.RecipeScriptApi):\n" +
        "    pass\n" +
        "\n" +
        "\n" +
        "@dataclass\n" +
        "class TEST_DEPS(recipe_test_api.RecipeTestApi):\n" +
        "    pass\n"
    )
    res = _run_check_deps(
        {"recipes/foo.py": original},
        [
            {
                "path": "recipes/foo.py",
                "line": 7,
                "end_line": 7,
                "edits": [
                    {
                        "line": 3,
                        "col": 1,
                        "end_line": 3,
                        "end_col": 1,
                        "replacement": "from RECIPE_MODULES.recipe_engine import step as step_module\n",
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
            },
        ],
    )
    asserts.eq(res.findings, (
        testing.finding(
            filepath = "recipes/foo.py",
            level = "error",
            message = "DEPS are malformatted. Run `shac fmt` to fix.",
            line = 7,
            end_line = 7,
            edits = [
                shac.edit(
                    "from RECIPE_MODULES.recipe_engine import step as step_module\n",
                    line = 3,
                    col = 1,
                    end_line = 3,
                    end_col = 1,
                ),
                shac.edit("    step: step_module.API\n", line = 7, end_line = 7),
                shac.edit("    step: step_module.TEST_API\n", line = 12, end_line = 12),
            ],
        ),
    ))
    asserts.eq(
        res.files["recipes/foo.py"],
        "from dataclasses import dataclass\n" +
        "from recipe_engine import recipe_api, recipe_test_api\n" +
        "from RECIPE_MODULES.recipe_engine import step as step_module\n" +
        "\n" +
        "\n" +
        "@dataclass\n" +
        "class DEPS(recipe_api.RecipeScriptApi):\n" +
        "    step: step_module.API\n" +
        "\n" +
        "\n" +
        "@dataclass\n" +
        "class TEST_DEPS(recipe_test_api.RecipeTestApi):\n" +
        "    step: step_module.TEST_API\n",
    )

def test_check_deps_insert_at_line_one():
    """Pure insertion at line 1 inserts imports above @dataclass without rewriting it."""
    original = (
        "@dataclass\n" +
        "class DEPS(RecipeScriptApi):\n" +
        "    pass\n"
    )
    res = _run_check_deps(
        {"recipes/foo.py": original},
        [
            {
                "path": "recipes/foo.py",
                "line": 3,
                "end_line": 3,
                "edits": [
                    {
                        "line": 1,
                        "col": 1,
                        "end_line": 1,
                        "end_col": 1,
                        "replacement": "from RECIPE_MODULES.fuchsia import local as local_module\n\n",
                    },
                    {
                        "line": 3,
                        "end_line": 3,
                        "replacement": "    local: local_module.API\n",
                    },
                ],
            },
        ],
    )
    asserts.eq(
        res.files["recipes/foo.py"],
        "from RECIPE_MODULES.fuchsia import local as local_module\n" +
        "\n" +
        "@dataclass\n" +
        "class DEPS(RecipeScriptApi):\n" +
        "    local: local_module.API\n",
    )

def test_check_deps_clean():
    """No findings are emitted when cleanup_deps.py exits 0."""
    res = _run_check_deps({"recipes/foo.py": ""}, [])
    asserts.eq(res.findings, ())

_APACHE_FILE = (
    "# Copyright 2022 The LUCI Authors. All rights reserved.\n" +
    "# Use of this source code is governed under the Apache License, Version 2.0\n" +
    "# that can be found in the LICENSE file.\n\n" +
    "x = 1\n"
)

def test_copyright_valid_and_excluded_files():
    """Configured copyright check accepts BSD headers and skips excluded paths."""
    res = testing.run(
        copyright,
        files = {
            "recipes/fuchsia.py": (
                "# Copyright 2026 The Fuchsia Authors. All rights reserved.\n" +
                "# Use of this source code is governed by a BSD-style license that can be\n" +
                "# found in the LICENSE file.\n\n" +
                "x = 1\n"
            ),
            "recipes/chromium.py": (
                "# Copyright 2020 The Chromium Authors.\n" +
                "# Use of this source code is governed by a BSD-style license that can be\n" +
                "# found in the LICENSE file.\n\n" +
                "x = 1\n"
            ),
            "recipes/foo.proto": (
                "// Copyright 2026 The Fuchsia Authors. All rights reserved.\n" +
                "// Use of this source code is governed by a BSD-style license that can be\n" +
                "// found in the LICENSE file.\n\n" +
                'syntax = "proto3";\n'
            ),
            "recipes.py": "#!/bin/sh\necho vendored\n",
            "recipe_modules/cipd_util/resources/hardlink.py": _APACHE_FILE,
            "recipes/contrib/edk2.resources/resize.py": _APACHE_FILE,
            "recipes/contrib/ninja.py": _APACHE_FILE,
        },
    )
    asserts.eq(res.findings, ())

def test_copyright_missing_or_disallowed_header():
    """Configured copyright check flags missing and non-BSD headers."""
    res = testing.run(
        copyright,
        files = {
            "recipes/missing.py": "x = 1\n",
            "recipes/missing.proto": 'syntax = "proto3";\n',
            "recipes/new_apache.py": _APACHE_FILE,
            # Verify `/recipes.py` exclusion stays anchored to the repo root.
            "recipes/recipes.py": "x = 1\n",
        },
    )
    asserts.eq(
        [(f.filepath, f.level) for f in res.findings],
        [
            ("recipes/missing.proto", "error"),
            ("recipes/missing.py", "error"),
            ("recipes/new_apache.py", "error"),
            ("recipes/recipes.py", "error"),
        ],
    )
