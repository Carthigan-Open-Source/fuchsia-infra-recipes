# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for uploading build and test outputs."""

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/checkout",
    "fuchsia/tricium_analyze",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = {
    "suggest_fx": Property(
        kind=bool, help="Value for api.tricium_analyze.suggest_fx", default=True
    ),
}


def RunSteps(api, suggest_fx):
    checkout = api.checkout.fuchsia_with_options(
        path=api.path["start_dir"],
        build=api.buildbucket.build,
        manifest="minimal",
        remote="https://fuchsia.googlesource.com/fuchsia",
    )

    api.tricium_analyze.checkout = checkout
    # arbitrary value, any path will work.
    api.tricium_analyze.black = api.path["start_dir"].join("black")

    exts = [
        "cml",
        "cpp",
        "go",
        "gn",
        "dart",
        "rs",
        "py",
        "o",
        "fidl",
        "test.fidl",
        "triage",
    ]
    with api.context(cwd=checkout.root_dir):
        for ext in exts:
            p = api.path["start_dir"].join("path", "to", "file.%s" % ext)
            api.path.mock_add_paths(p)
            api.tricium_analyze.suggest_fx = suggest_fx
            api.tricium_analyze(p)

        # Re-analyzing another C++ file won't re-run the analysis.
        api.tricium_analyze(
            api.path["start_dir"].join("path", "to", "another", "file.cpp")
        )


def GenTests(api):
    clang_tidy_errors_json = {
        "Diagnostics": [
            {
                "DiagnosticMessage": {
                    "FileOffset": 12,
                    "Message": "error",
                    "FilePath": "../../path/to/file.cpp",
                },
                "DiagnosticName": "fuchsia-default",
            }
        ]
    }

    clang_tidy_errors_json_bad_offset = {
        "Diagnostics": [
            {
                "DiagnosticMessage": {
                    "FileOffset": 65,
                    "Message": "error",
                    "FilePath": "../../path/to/file.cpp",
                },
                "DiagnosticName": "fuchsia-default",
            }
        ]
    }

    go_vet_output = """go: finding github.com/julienschmidt/httprouter v1.2.0
go: extracting golang.org/x/text v0.3.2
# fuchsia.googlesource.com/tools/artifacts
{
	"fuchsia.googlesource.com/tools/artifacts": {
		"unreachable": [
			{
				"posn": "/b/s/w/ir/k/go/src/fuchsia.googlesource.com/tools/artifacts/artifacts.go:39:2",
				"message": "unreachable code"
			}
		]
	}
}
"""

    go_vet_output_no_warnings = """go: finding github.com/julienschmidt/httprouter v1.2.0
go: extracting golang.org/x/text v0.3.2
# fuchsia.googlesource.com/tools/artifacts
{}
"""

    fidl_lint_errors_json = [
        {
            "category": "fidl-lint/vector-bounds-not-specified",
            "message": "Specify bounds for vector",
            "path": "topaz/app/term/term.fidl",
            "start_line": 29,
            "start_char": 14,
            "end_line": 29,
            "end_char": 20,
            "suggestions": [],
        },
        {
            "category": "fidl-lint/invalid-case-for-decl-name",
            "end_char": 29,
            "end_line": 23,
            "message": "structs must be named in UpperCamelCase",
            "path": "zircon/tools/fidl/examples/types.test.fidl",
            "start_char": 7,
            "start_line": 23,
            "suggestions": [
                {
                    "description": "change 'this_is_another_struct' to 'ThisIsAnotherStruct'",
                    "replacements": [
                        {
                            "end_char": 29,
                            "end_line": 23,
                            "path": "zircon/tools/fidl/examples/types.test.fidl",
                            "replacement": "ThisIsAnotherStruct",
                            "start_char": 7,
                            "start_line": 23,
                        }
                    ],
                }
            ],
        },
    ]

    try_build = api.buildbucket.try_build(
        git_repo="https://fuchsia.googlesource.com/topaz"
    )

    yield (api.test("no_analysis") + try_build)

    yield (
        api.test("black")
        + try_build
        + api.properties(**{"analyses": ["Black"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.py.check file formatting",
            stdout=api.raw_io.output("path/to/file.py"),
        )
    )

    yield (
        api.test("clang_tidy")
        + try_build
        + api.properties(**{"analyses": ["CLANGTIdY"]})  # check case-insensitivity
        + api.step_data(
            "analyze [START_DIR]/path/to/file.cpp.clang-tidy.load yaml",
            stdout=api.json.output(clang_tidy_errors_json),
        )
    )

    yield (
        api.test("clang_tidy_error")
        + try_build
        + api.properties(**{"analyses": ["ClangTidy"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.cpp.clang-tidy.clang-tidy-diff.py",
            retcode=1,
        )
    )

    yield (
        api.test("clang_tidy_bad_offset")
        + try_build
        + api.properties(**{"analyses": ["ClangTidy"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.cpp.clang-tidy.load yaml",
            stdout=api.json.output(clang_tidy_errors_json_bad_offset),
        )
    )

    yield (
        api.test("go_vet")
        + try_build
        + api.properties(**{"analyses": ["GoVet"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.go.go vet.run",
            stderr=api.raw_io.output(go_vet_output),
        )
    )

    yield (
        api.test("go_vet_no_warnings")
        + try_build
        + api.properties(**{"analyses": ["GoVet"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.go.go vet.run",
            stderr=api.raw_io.output(go_vet_output_no_warnings),
        )
    )

    yield (
        api.test("fidl_lint")
        + try_build
        + api.properties(**{"analyses": ["FidlLint"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.fidl.fidl-lint.run",
            stdout=api.json.output(fidl_lint_errors_json),
        )
    )

    yield (
        api.test("clang_format")
        + try_build
        + api.properties(**{"analyses": ["ClangFormat"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.cpp.check file formatting",
            stdout=api.raw_io.output("path/to/file.cpp"),
        )
    )

    yield (
        api.test("gofmt")
        + try_build
        + api.properties(**{"analyses": ["GoFmt"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.go.check file formatting",
            stdout=api.raw_io.output("path/to/file.go"),
        )
    )

    yield (
        api.test("gn_format")
        + try_build
        + api.properties(**{"analyses": ["GNFormat"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.gn.check file formatting",
            stdout=api.raw_io.output("path/to/file.gn"),
        )
    )

    yield (
        api.test("rustfmt")
        + try_build
        + api.properties(**{"analyses": ["RustFmt"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.rs.check file formatting",
            stdout=api.raw_io.output("path/to/file.rs"),
        )
    )

    yield (
        api.test("yapf")
        + try_build
        + api.properties(**{"analyses": ["Yapf"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.py.check file formatting",
            stdout=api.raw_io.output("path/to/file.py"),
        )
    )

    yield (
        api.test("yapf-no-fx")
        + try_build
        + api.properties(**{"analyses": ["Yapf"], "suggest_fx": False})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.py.check file formatting",
            stdout=api.raw_io.output("path/to/file.py"),
        )
    )

    yield (
        api.test("dartfmt")
        + try_build
        + api.properties(**{"analyses": ["DartFmt"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.dart.check file formatting",
            stdout=api.raw_io.output("path/to/file.dart"),
        )
    )

    yield (
        api.test("fidl_format")
        + try_build
        + api.properties(**{"analyses": ["FidlFormat"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.fidl.check file formatting",
            stdout=api.raw_io.output("path/to/file.fidl"),
        )
    )

    yield (
        api.test("cmc")
        + try_build
        + api.properties(**{"analyses": ["CmlFormat"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.cml.check file formatting",
            stdout=api.raw_io.output("path/to/file.cml"),
        )
    )

    yield (
        api.test("json5")
        + try_build
        + api.properties(**{"analyses": ["Json5Format"]})
        + api.step_data(
            "analyze [START_DIR]/path/to/file.triage.check file formatting",
            stdout=api.raw_io.output("path/to/file.triage"),
        )
    )
