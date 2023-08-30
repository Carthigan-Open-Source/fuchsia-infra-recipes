# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.go.fuchsia.dev.shac_project.shac.internal.sarif import sarif as sarif_pb2

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/shac",
    "recipe_engine/path",
    "recipe_engine/proto",
]


def RunSteps(api):
    checkout_dir = api.path.mkdtemp("checkout")
    shac_path = checkout_dir.join("shac")
    api.shac.check(root=checkout_dir, shac_path=shac_path, revision="abc123")


def GenTests(api):
    yield api.buildbucket_util.test("pass")

    yield (
        api.buildbucket_util.test("fail", tryjob=True, status="FAILURE")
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
