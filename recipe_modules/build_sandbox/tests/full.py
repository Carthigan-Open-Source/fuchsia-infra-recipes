# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/build_sandbox",
    "fuchsia/buildproxywrap",
    "recipe_engine/context",
    "recipe_engine/path",
    "recipe_engine/platform",
]


def RunSteps(api):
    api.build_sandbox.run(
        "test build",
        ["echo", "hello"],
        ro_mounts=[api.path.start_dir],
        rw_mounts=[api.path.cleanup_dir],
        env={"TEST_VAR": "TEST_VAL"},
    )

    with api.context(
        env={
            "LUCI_CONTEXT": "/path/to/luci_context.json",
            "GCE_METADATA_HOST": "metadata.google.internal",
        }
    ):
        api.build_sandbox.run(
            "test build with luci and gce",
            ["echo", "hello"],
        )

    bpw = api.buildproxywrap.new_instance()
    api.build_sandbox.run(
        "test build with bpw",
        ["echo", "hello"],
        bpw=bpw,
    )

    api.build_sandbox.run(
        "test build unsandboxed",
        ["echo", "hello"],
        use_sandboxing=False,
    )

    api.build_sandbox.run(
        "test build unsandboxed with bpw",
        ["echo", "hello"],
        bpw=bpw,
        use_sandboxing=False,
    )


def GenTests(api):
    yield api.test("default")
    yield api.test("mac") + api.platform("mac", 64)
