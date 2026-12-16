# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from google.protobuf import json_format, struct_pb2

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.fuchsia.dev.shac_project.shac.internal.sarif import sarif as sarif_pb2
from PB.recipe_modules.fuchsia.shac.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    git as git_module,
    shac as shac_module,
)
from RECIPE_MODULES.recipe_engine import (
    json as json_module,
    path as path_module,
    properties as properties_module,
    proto as proto_module,
)

INLINE_PROPERTIES_PROTO = """
message InputProperties {
    bool no_all = 1;
    bool run_tests = 2;
    string diff_base = 3;
}
"""


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    path: path_module.API
    shac: shac_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    git: git_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API
    proto: proto_module.TEST_API


PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout_dir = api.path.mkdtemp("checkout")
    shac_path = checkout_dir / "shac"
    api.shac.check(
        root=checkout_dir,
        shac_path=shac_path,
        runtime_vars={"foo": "bar", "baz": "quux"},
        all_files=not props.no_all,
        diff_base=props.diff_base or None,
    )
    if props.run_tests:
        api.shac.test(
            root=checkout_dir,
            shac_path=shac_path,
            runtime_vars={"foo": "bar"},
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.buildbucket_util.test("pass")

    yield (
        api.buildbucket_util.test("tests_pass")
        + api.properties(InputProperties(run_tests=True))
        + api.step_data(
            "shac test",
            api.json.output(
                [{"name": "test_foo", "file": "foo_test.star", "status": "PASS"}]
            ),
        )
    )

    yield (
        api.buildbucket_util.test("tests_fail", status="FAILURE")
        + api.properties(InputProperties(run_tests=True))
        + api.step_data(
            "shac test",
            api.json.output(
                [
                    {"name": "test_foo", "file": "foo_test.star", "status": "PASS"},
                    *(
                        {
                            "name": f"test_bar{i}",
                            "file": "bar_test.star",
                            "status": "FAIL",
                            "error": "assertion failed",
                        }
                        for i in range(12)
                    ),
                ]
            ),
            retcode=1,
        )
    )

    yield (
        api.buildbucket_util.test("tests_fail_single", status="FAILURE")
        + api.properties(InputProperties(run_tests=True))
        + api.step_data(
            "shac test",
            api.json.output(
                [
                    {
                        "name": "test_bar",
                        "file": "bar_test.star",
                        "status": "FAIL",
                        "error": "assertion failed",
                    }
                ]
            ),
            retcode=1,
        )
    )

    yield (
        api.buildbucket_util.test("tests_fail_no_output", status="FAILURE")
        + api.properties(InputProperties(run_tests=True))
        + api.step_data("shac test", api.json.output(None), retcode=1)
    )

    yield (
        api.buildbucket_util.test("affected_only")
        + api.properties(InputProperties(no_all=True))
    )

    yield (
        api.buildbucket_util.test("affected_only_with_diff_base")
        + api.properties(InputProperties(no_all=True, diff_base="HEAD~1"))
        + api.post_check(
            post_process.StepCommandContains,
            "shac check",
            ["--diff-base=HEAD~1"],
        )
        + api.post_check(
            post_process.StepCommandDoesNotContain,
            "shac check",
            ["--all"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield api.buildbucket_util.test(
        "change_in_different_repo", repo="other_repo", tryjob=True
    )

    yield (
        api.buildbucket_util.test("fail", tryjob=True, status="FAILURE")
        + api.git.get_changed_files(
            "report shac findings.get changed files.git diff-tree",
            ["src/script.py"],
        )
        + api.git.rev_parse("report shac findings.git rev-parse", "abcdef123456")
        + api.step_data(
            "shac check",
            api.proto.output(
                sarif_pb2.Document(
                    runs=[
                        sarif_pb2.Run(
                            tool=sarif_pb2.Tool(
                                driver=sarif_pb2.ToolComponent(name="foo")
                            ),
                            results=[
                                sarif_pb2.Result(
                                    level="error",
                                    message=sarif_pb2.Message(text="comment"),
                                    locations=[
                                        sarif_pb2.Location(
                                            physical_location=sarif_pb2.PhysicalLocation(
                                                artifact_location=sarif_pb2.ArtifactLocation(
                                                    uri="src/script.py",
                                                ),
                                                region=sarif_pb2.Region(
                                                    start_line=10,
                                                    start_column=5,
                                                    end_line=11,
                                                    end_column=7,
                                                ),
                                            )
                                        )
                                    ],
                                ),
                                sarif_pb2.Result(
                                    level="warning",
                                    message=sarif_pb2.Message(
                                        text="finding in an unchanged file"
                                    ),
                                    locations=[
                                        sarif_pb2.Location(
                                            physical_location=sarif_pb2.PhysicalLocation(
                                                artifact_location=sarif_pb2.ArtifactLocation(
                                                    uri="src/unchanged.py",
                                                ),
                                            )
                                        )
                                    ],
                                ),
                                sarif_pb2.Result(
                                    level="error",
                                    message=sarif_pb2.Message(
                                        text="file-level comment"
                                    ),
                                    locations=[
                                        sarif_pb2.Location(
                                            physical_location=sarif_pb2.PhysicalLocation(
                                                artifact_location=sarif_pb2.ArtifactLocation(
                                                    uri="src/script.py",
                                                ),
                                            )
                                        )
                                    ],
                                ),
                                sarif_pb2.Result(
                                    level="error",
                                    message=sarif_pb2.Message(text="found an issue"),
                                    locations=[
                                        sarif_pb2.Location(
                                            physical_location=sarif_pb2.PhysicalLocation(
                                                artifact_location=sarif_pb2.ArtifactLocation(
                                                    uri="src/script.py",
                                                ),
                                                region=sarif_pb2.Region(
                                                    start_line=4,
                                                    start_column=2,
                                                    end_line=5,
                                                    end_column=1,
                                                ),
                                            )
                                        )
                                    ],
                                    fixes=[
                                        sarif_pb2.Fix(
                                            description=sarif_pb2.Message(
                                                text="here's how to fix it"
                                            ),
                                            artifact_changes=[
                                                sarif_pb2.ArtifactChange(
                                                    artifact_location=sarif_pb2.ArtifactLocation(
                                                        uri="src/script.py",
                                                    ),
                                                    replacements=[
                                                        sarif_pb2.Replacement(
                                                            deleted_region=sarif_pb2.Region(
                                                                start_line=10,
                                                                start_column=4,
                                                            ),
                                                            inserted_content=sarif_pb2.ArtifactContent(
                                                                text=(
                                                                    "replacement text"
                                                                )
                                                            ),
                                                        ),
                                                        sarif_pb2.Replacement(
                                                            inserted_content=sarif_pb2.ArtifactContent(
                                                                text=(
                                                                    "replacement"
                                                                    " for whole"
                                                                    " file"
                                                                )
                                                            ),
                                                        ),
                                                    ],
                                                )
                                            ],
                                        )
                                    ],
                                ),
                            ],
                        ),
                        sarif_pb2.Run(
                            tool=sarif_pb2.Tool(
                                driver=sarif_pb2.ToolComponent(
                                    name="patchset_level_checker"
                                )
                            ),
                            results=[
                                sarif_pb2.Result(
                                    level="error",
                                    message=sarif_pb2.Message(text="found an issue"),
                                ),
                            ],
                        ),
                        sarif_pb2.Run(
                            tool=sarif_pb2.Tool(
                                driver=sarif_pb2.ToolComponent(
                                    name="commit_message_checker"
                                )
                            ),
                            results=[
                                sarif_pb2.Result(
                                    level="error",
                                    message=sarif_pb2.Message(text="found an issue"),
                                    locations=[
                                        sarif_pb2.Location(
                                            physical_location=sarif_pb2.PhysicalLocation(
                                                artifact_location=sarif_pb2.ArtifactLocation(
                                                    # Empty uri indicates the
                                                    # commit message.
                                                    uri="/COMMIT_MSG",
                                                    properties={
                                                        "commit": "abcdef123456"
                                                    },
                                                ),
                                                region=sarif_pb2.Region(
                                                    start_line=4,
                                                    start_column=2,
                                                    end_line=5,
                                                    end_column=1,
                                                ),
                                            )
                                        )
                                    ],
                                ),
                            ],
                        ),
                        sarif_pb2.Run(
                            tool=sarif_pb2.Tool(
                                driver=sarif_pb2.ToolComponent(
                                    name="check_with_lots_of_errors"
                                )
                            ),
                            results=[
                                sarif_pb2.Result(
                                    level="error",
                                    message=sarif_pb2.Message(
                                        text="oops there's a problem"
                                    ),
                                    locations=[
                                        sarif_pb2.Location(
                                            physical_location=sarif_pb2.PhysicalLocation(
                                                artifact_location=sarif_pb2.ArtifactLocation(
                                                    uri="src/script.py",
                                                ),
                                                region=sarif_pb2.Region(start_line=i),
                                            )
                                        )
                                    ],
                                )
                                for i in range(20)
                            ],
                        ),
                    ],
                )
            ),
            retcode=1,
        )
    )

    yield (
        api.buildbucket_util.test("ci_fail", status="FAILURE")
        + api.step_data(
            "shac check",
            api.proto.output(
                sarif_pb2.Document(
                    runs=[
                        sarif_pb2.Run(
                            tool=sarif_pb2.Tool(
                                driver=sarif_pb2.ToolComponent(name="foo")
                            ),
                            results=[
                                sarif_pb2.Result(
                                    level="error",
                                    message=sarif_pb2.Message(text="found an issue"),
                                    locations=[
                                        sarif_pb2.Location(
                                            physical_location=sarif_pb2.PhysicalLocation(
                                                artifact_location=sarif_pb2.ArtifactLocation(
                                                    uri="src/script.py",
                                                ),
                                                region=sarif_pb2.Region(
                                                    start_line=4,
                                                    start_column=2,
                                                    end_line=5,
                                                    end_column=1,
                                                ),
                                            )
                                        )
                                    ],
                                    fixes=[
                                        sarif_pb2.Fix(
                                            description=sarif_pb2.Message(
                                                text="here's how to fix it"
                                            ),
                                            artifact_changes=[
                                                sarif_pb2.ArtifactChange(
                                                    artifact_location=sarif_pb2.ArtifactLocation(
                                                        uri="src/script.py",
                                                    ),
                                                    replacements=[
                                                        sarif_pb2.Replacement(
                                                            inserted_content=sarif_pb2.ArtifactContent(
                                                                text=(
                                                                    "replacement"
                                                                    " for whole"
                                                                    " file"
                                                                )
                                                            ),
                                                        ),
                                                    ],
                                                )
                                            ],
                                        )
                                    ],
                                ),
                            ],
                        ),
                    ],
                )
            ),
            retcode=1,
        )
    )

    get_labels_step_name = "report shac findings.get labels"
    needed_label_shac_document = sarif_pb2.Document(
        runs=[
            sarif_pb2.Run(
                tool=sarif_pb2.Tool(driver=sarif_pb2.ToolComponent(name="foo")),
                results=[
                    sarif_pb2.Result(
                        level="warning",
                        message=sarif_pb2.Message(text="properties"),
                        locations=[
                            sarif_pb2.Location(
                                physical_location=sarif_pb2.PhysicalLocation(
                                    artifact_location=sarif_pb2.ArtifactLocation(
                                        uri="src/script.py",
                                    ),
                                    region=sarif_pb2.Region(
                                        start_line=4,
                                        start_column=2,
                                        end_line=5,
                                        end_column=1,
                                    ),
                                )
                            )
                        ],
                        properties=json_format.ParseDict(
                            {"fail_if_missing_label": "Needed-Review"},
                            struct_pb2.Struct(),
                        ),
                    )
                ],
            ),
        ],
    )

    label_missing = api.json.output({"labels": {}})
    label_vote_missing = api.json.output(
        {"labels": {"Needed-Review": {"default_value": 0}}}
    )
    label_has_vote = api.json.output(
        {"labels": {"Needed-Review": {"approved": {"_account_id": 10001}}}}
    )

    yield (
        api.buildbucket_util.test(
            "missing_label_vote_overrides_to_fail", tryjob=True, status="FAILURE"
        )
        + api.git.get_changed_files(
            "report shac findings.get changed files.git diff-tree",
            ["src/script.py"],
        )
        + api.step_data("shac check", api.proto.output(needed_label_shac_document))
        + api.step_data(get_labels_step_name, label_vote_missing)
    )

    yield (
        api.buildbucket_util.test(
            "missing_label_overrides_to_fail", tryjob=True, status="FAILURE"
        )
        + api.git.get_changed_files(
            "report shac findings.get changed files.git diff-tree",
            ["src/script.py"],
        )
        + api.step_data("shac check", api.proto.output(needed_label_shac_document))
        + api.step_data(get_labels_step_name, label_missing)
    )

    yield (
        api.buildbucket_util.test("label_with_vote_allows_pass", tryjob=True)
        + api.git.get_changed_files(
            "report shac findings.get changed files.git diff-tree",
            ["src/script.py"],
        )
        + api.step_data("shac check", api.proto.output(needed_label_shac_document))
        + api.step_data(get_labels_step_name, label_has_vote)
    )

    yield (
        api.buildbucket_util.test("label_needed_for_unrelated_file_passes", tryjob=True)
        + api.git.get_changed_files(
            "report shac findings.get changed files.git diff-tree",
            ["shac/script.star"],
        )
        + api.step_data("shac check", api.proto.output(needed_label_shac_document))
    )

    yield (
        api.buildbucket_util.test(
            "missing_label_is_empty_string_fails", tryjob=True, status="FAILURE"
        )
        + api.git.get_changed_files(
            "report shac findings.get changed files.git diff-tree",
            ["src/script.py"],
        )
        + api.step_data(
            "shac check",
            api.proto.output(
                sarif_pb2.Document(
                    runs=[
                        sarif_pb2.Run(
                            tool=sarif_pb2.Tool(
                                driver=sarif_pb2.ToolComponent(name="foo")
                            ),
                            results=[
                                sarif_pb2.Result(
                                    level="warning",
                                    message=sarif_pb2.Message(text="properties"),
                                    locations=[
                                        sarif_pb2.Location(
                                            physical_location=sarif_pb2.PhysicalLocation(
                                                artifact_location=sarif_pb2.ArtifactLocation(
                                                    uri="src/script.py",
                                                ),
                                                region=sarif_pb2.Region(
                                                    start_line=4,
                                                    start_column=2,
                                                    end_line=5,
                                                    end_column=1,
                                                ),
                                            )
                                        )
                                    ],
                                    properties=json_format.ParseDict(
                                        {"fail_if_missing_label": ""},
                                        struct_pb2.Struct(),
                                    ),
                                )
                            ],
                        ),
                    ],
                )
            ),
        )
    )

    yield (
        api.buildbucket_util.test("ci_missing_label_does_not_look_for_label")
        + api.step_data("shac check", api.proto.output(needed_label_shac_document))
    )

    yield (
        api.buildbucket_util.test(
            "ci_missing_label_commit_message_does_not_look_for_label"
        )
        + api.step_data(
            "shac check",
            api.proto.output(
                sarif_pb2.Document(
                    runs=[
                        sarif_pb2.Run(
                            tool=sarif_pb2.Tool(
                                driver=sarif_pb2.ToolComponent(
                                    name="commit_message_checker"
                                )
                            ),
                            results=[
                                sarif_pb2.Result(
                                    level="warning",
                                    message=sarif_pb2.Message(
                                        text="commit message check"
                                    ),
                                    locations=[
                                        sarif_pb2.Location(
                                            physical_location=sarif_pb2.PhysicalLocation(
                                                artifact_location=sarif_pb2.ArtifactLocation(
                                                    uri="",
                                                ),
                                            )
                                        )
                                    ],
                                    properties=json_format.ParseDict(
                                        {"fail_if_missing_label": "Needed-Review"},
                                        struct_pb2.Struct(),
                                    ),
                                ),
                            ],
                        ),
                    ],
                )
            ),
        )
    )

    yield (
        api.buildbucket_util.test(
            "previous_commit_message_finding_fails", status="FAILURE"
        )
        + api.git.rev_parse("report shac findings.git rev-parse", "currentcommit")
        + api.step_data(
            "shac check",
            api.proto.output(
                sarif_pb2.Document(
                    runs=[
                        sarif_pb2.Run(
                            tool=sarif_pb2.Tool(
                                driver=sarif_pb2.ToolComponent(
                                    name="commit_message_checker"
                                )
                            ),
                            results=[
                                sarif_pb2.Result(
                                    level="error",
                                    message=sarif_pb2.Message(
                                        text="previous commit finding"
                                    ),
                                    locations=[
                                        sarif_pb2.Location(
                                            physical_location=sarif_pb2.PhysicalLocation(
                                                artifact_location=sarif_pb2.ArtifactLocation(
                                                    uri="/COMMIT_MSG",
                                                    properties={
                                                        "commit": "previouscommit"
                                                    },
                                                ),
                                            )
                                        )
                                    ],
                                ),
                            ],
                        ),
                    ],
                )
            ),
            retcode=1,
        )
    )
