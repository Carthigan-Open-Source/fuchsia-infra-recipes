# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""
Runs static analysis checks defined in shac.star in an arbitrary repository.
"""

import collections

from PB.recipes.fuchsia.shac import InputProperties
from PB.go.fuchsia.dev.shac_project.shac.internal.sarif import sarif as sarif_pb2

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/ensure_tool",
    "fuchsia/gerrit",
    "fuchsia/git_checkout",
    "recipe_engine/buildbucket",
    "recipe_engine/file",
    "recipe_engine/properties",
    "recipe_engine/proto",
    "recipe_engine/resultdb",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    checkout_dir, revision = api.git_checkout(repo=props.remote)

    shac_path = api.ensure_tool("shac", api.resource("tool_manifest.json"))
    cmd = [
        shac_path,
        "check",
        # Run checks on all files, not just affected files. New static analysis
        # errors can appear in unaffected files on changes that affect shac
        # Starlark files or any scripts/tools that shac interfaces with, so it
        # can't be assumed that new findings can only show up in affected files.
        "--all",
        "--root",
        checkout_dir,
        "--json-output",
        api.proto.output(sarif_pb2.Document, "JSONPB"),
    ]
    step = api.step(
        "shac check",
        api.resultdb.wrap(cmd),
        ok_ret=(0, 1),
        step_test_data=lambda: api.proto.test_api.output(sarif_pb2.Document()),
    )
    if step.retcode:
        step.presentation.status = api.step.FAILURE

    comments = collections.defaultdict(list)
    for run in step.proto.output.runs:
        check_name = run.tool.driver.name
        for result in run.results:
            # Schema:
            # https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#robot-comment-input
            comment = {
                "robot_id": check_name,
                "robot_run_id": f"{revision}/{check_name}",
                "message": result.message.text,
                "fix_suggestions": [
                    {
                        "description": fix.description.text,
                        "replacements": [
                            {
                                "path": change.artifact_location.uri,
                                "range": sarif_region_to_gerrit_range(
                                    api,
                                    repl.deleted_region,
                                    checkout_dir.join(change.artifact_location.uri),
                                ),
                                "replacement": repl.inserted_content.text,
                            }
                            for change in fix.artifact_changes
                            for repl in change.replacements
                        ],
                    }
                    for fix in result.fixes
                ],
            }
            if result.locations:
                loc = result.locations[0].physical_location
                path = loc.artifact_location.uri or "/COMMIT_MSG"
                # If start_line equals 0, then the whole region is zeroes, which
                # indicates the entire file. Gerrit applies the comment to the
                # entire file if `range` is unset.
                if loc.region.start_line > 0:
                    comment["range"] = sarif_region_to_gerrit_range(
                        api, loc.region, checkout_dir.join(path)
                    )
            else:
                path = "/PATCHSET_LEVEL"
            comment["path"] = path
            comments[path].append(comment)

    bb_input = api.buildbucket.build.input
    if comments and api.buildbucket_util.is_tryjob and bb_input.gerrit_changes:
        gerrit_change = bb_input.gerrit_changes[0]
        api.gerrit.set_review(
            "send robot comments",
            change_id=str(gerrit_change.change),
            revision=str(gerrit_change.patchset),
            host=gerrit_change.host,
            robot_comments=comments,
        )

    if step.retcode:
        msg = "Checks failed"
        if comments:
            msg += ":\n\n"
            failed_checks = set(
                c["robot_id"] for cmts in comments.values() for c in cmts
            )
            for check in sorted(failed_checks):
                msg += f"- {check}"
        raise api.step.StepFailure(msg)


def sarif_region_to_gerrit_range(api, region, path):
    # If start_line is zero than all other fields are assumed to be zero, which
    # indicates the entire file.
    if region.start_line == 0:
        # Gerrit has no shortcut for regions that apply to the entire file, we
        # must read the whole file to determine what the end line and column
        # should be.
        lines = api.file.read_text(f"read {path}", path).split("\n")
        region = sarif_pb2.Region(
            start_line=1,
            start_column=1,
            end_line=len(lines),
            end_column=len(lines[-1]) + 1,
        )
    # SARIF uses 1-based line and column numbers, whereas Gerrit comment ranges
    # use 1-based line numbers but 0-based column numbers. Both use an exclusive
    # end column number.
    # https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#comment-range
    return {
        "start_line": region.start_line,
        "start_character": region.start_column - 1,
        "end_line": region.end_line,
        "end_character": region.end_column - 1,
    }


def GenTests(api):
    def properties():
        return api.properties(remote="https://foo.googlesource.com/bar")

    yield (api.buildbucket_util.test("pass") + properties())

    yield (
        api.buildbucket_util.test("fail", tryjob=True, status="FAILURE")
        + properties()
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
                                                            deleted_region=sarif_pb2.Region(
                                                                start_line=10,
                                                                start_column=4,
                                                                end_line=10,
                                                                end_column=8,
                                                            ),
                                                            inserted_content=sarif_pb2.ArtifactContent(
                                                                text="replacement text"
                                                            ),
                                                        ),
                                                        sarif_pb2.Replacement(
                                                            inserted_content=sarif_pb2.ArtifactContent(
                                                                text="replacement for whole file"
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
                                    name="commit_message_checker"
                                )
                            ),
                            results=[
                                sarif_pb2.Result(
                                    level="error",
                                    message=sarif_pb2.Message(text="found an issue"),
                                ),
                            ],
                        ),
                    ],
                )
            ),
            retcode=1,
        )
    )
