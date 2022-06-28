# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.go.chromium.org.luci.cv.api.config.v2 import config as cv_config_pb2
from PB.go.chromium.org.luci.milo.api.config import project as milo_pb2

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/luci_config",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/path",
    "recipe_engine/properties",
]

from recipe_engine.recipe_api import Property


PROPERTIES = {
    "console_exists": Property(
        kind=bool,
        default=True,
        help="Whether the milo console exists in the mock data.",
    )
}


def RunSteps(api, console_exists):
    assert api.luci_config.commit_queue(local_dir=api.path["start_dir"])
    assert api.luci_config.buildbucket()
    console = api.luci_config.get_milo_console("global_ci")
    assert not console_exists or console


def GenTests(api):
    yield (
        api.status_check.test("basic")
        + api.buildbucket.try_build(project="project")
        + api.luci_config.mock_local_config(
            "project", "commit-queue.cfg", cv_config_pb2.Config()
        )
        + api.luci_config.mock_config(
            "project",
            "luci-milo.cfg",
            milo_pb2.Project(consoles=[milo_pb2.Console(id="global_ci")]),
        )
    )

    yield (
        api.status_check.test("nonexistent_console")
        + api.properties(console_exists=False)
        + api.buildbucket.try_build("project")
        + api.luci_config.mock_local_config(
            "project", "commit-queue.cfg", cv_config_pb2.Config()
        )
        + api.luci_config.mock_config("project", "luci-milo.cfg", milo_pb2.Project())
    )
