# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from google.protobuf import json_format as jsonpb

from recipe_engine import recipe_test_api

from PB.go.fuchsia.dev.fuchsia.tools.integration.fint.proto import (
    build_artifacts as fint_build_artifacts_pb2,
)
from PB.go.fuchsia.dev.fuchsia.tools.integration.fint.proto import (
    set_artifacts as fint_set_artifacts_pb2,
)


class FuchsiaBuildTestApi(recipe_test_api.RecipeTestApi):
    def mock_triage_sources_manifest(self):
        """Returns a mock triage_sources.json file."""
        return ["../../config.triage", "../../other/config.triage"]

    def mock_ctf_fidl_methods_manifest(self):
        """returns a mock ctf_fidl_method_summary.json file."""
        return ["ctf_fidl_method_summary.json"]

    def create_shards(self, with_multipliers=False, nesting=None, with_skipped=False):
        """Returns mock step data for test shards.

        This should be used by any test which expects to shard tests.

        Args:
            with_multipliers (bool): Whether to create multiplier shards.
            nesting (str or None): Top-level step name under which the sharding
                step is nested.
            with_skipped (bool): Whether to create skipped shards.
        """
        shards = [
            self.m.testsharder.shard(
                name="Vim2",
                tests=["test"],
                dimensions=dict(device_type="Khadas Vim2 Max"),
            ),
        ]
        if with_multipliers:
            shards.append(
                self.m.testsharder.shard(
                    name="multiplied:Vim2-test",
                    tests=["test"] * 2,
                    dimensions=dict(device_type="Khadas Vim2 Max"),
                ),
            )
        if with_skipped:
            shards.append(
                self.m.testsharder.shard(
                    name="unaffected:NUC",
                    skippable=True,
                    tests=["test1", "test2"],
                    dimensions=dict(device_type="NUC"),
                    summary_if_skipped={
                        "tests": [
                            {
                                "name": "test1",
                                "result": "SKIP",
                            },
                            {
                                "name": "test2",
                                "result": "SKIP",
                            },
                        ],
                    },
                )
            )
        step_name = "create test shards"
        if nesting:  # pragma: no cover
            step_name = f"{nesting}.{step_name}"
        return self.m.testsharder.execute(step_name=step_name, shards=shards)

    def fint_build_artifacts_proto(self, **kwargs):
        final_kwargs = {
            "built_images": [
                {"name": "zircon-a", "type": "zbi", "path": "fuchsia.zbi"}
            ],
            "ninja_duration_seconds": 15 * 60,
            "log_files": {"some_cmd_stdout": "/tmp/stdout.txt"},
        }
        final_kwargs.update(kwargs)
        return jsonpb.ParseDict(final_kwargs, fint_build_artifacts_pb2.BuildArtifacts())

    def fint_build_artifacts(self, **kwargs):
        proto = self.fint_build_artifacts_proto(**kwargs)
        return self.step_data(
            "build.read fint build artifacts", self.m.file.read_proto(proto)
        )

    def fint_set_artifacts(self, **kwargs):
        final_kwargs = {
            "metadata": {
                "product": "//products/core.gni",
                "board": "//boards/x64.gni",
            },
        }
        final_kwargs.update(kwargs)
        return self.step_data(
            "build.read fint set artifacts",
            self.m.file.read_proto(fint_set_artifacts_pb2.SetArtifacts(**final_kwargs)),
        )

    def load_skipped_shards(self, nesting=None):
        prefix = f"{nesting}." if nesting else ""
        return self.step_data(
            prefix + "download test orchestration inputs.load skipped shards",
            self.m.file.read_json(
                [
                    {
                        "name": "unaffected:NUC",
                        "env_name": "NUC-x64",
                        "from_fuchsia": True,
                        "summary": {
                            "tests": [
                                {
                                    "name": "test1",
                                    "result": "SKIP",
                                },
                                {
                                    "name": "test2",
                                    "result": "SKIP",
                                },
                            ],
                        },
                    }
                ]
            ),
        )

    def load_shards(self, nesting=None):
        prefix = f"{nesting}." if nesting else ""
        return self.step_data(
            prefix + "download test orchestration inputs.load shards",
            self.m.file.read_json(
                [
                    {
                        "name": "unaffected:NUC",
                        "skippable": True,
                        "env_name": "NUC-x64",
                        "environment": {
                            "dimensions": {"device_type": "NUC", "cpu": "x64"}
                        },
                        "targets_fuchsia": True,
                        "host_cpu": "NUC",
                        "summary_if_skipped": {
                            "tests": [
                                {
                                    "name": "test1",
                                    "result": "SKIP",
                                },
                                {
                                    "name": "test2",
                                    "result": "SKIP",
                                },
                            ],
                        },
                        "tests": [
                            {
                                "name": "test1",
                                "result": "SKIP",
                            },
                            {
                                "name": "test2",
                                "result": "SKIP",
                            },
                        ],
                    }
                ]
            ),
        )
