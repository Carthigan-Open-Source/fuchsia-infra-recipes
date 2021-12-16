# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/fxt",
    "fuchsia/status_check",
    "recipe_engine/step",
]


def RunSteps(api):
    with api.step.nest("test") as presentation:
        resp = api.fxt.launch(
            "launch tests",
            bucket="foo-bucket",
            namespace="123456",
            name="test-name",
            tap_projects=["tap-project1", "tap-project2"],
            guitar_projects={
                "guitar-project1": "guitar-cluster2",
                "guitar-project2": "guitar-cluster2",
            },
            sdk_mode=True,
            presentation=presentation,
        )
        api.fxt.monitor(
            "monitor tests",
            tap_request_id=resp["tap_request_id"],
            guitar_project_request_ids=resp["guitar_project_request_ids"],
        )
        api.fxt.cleanup("cleanup workspace", workspace=resp["workspace"])

        api.fxt.use_staging_host = True
        api.fxt.monitor(
            "monitor tests using staging host",
            tap_request_id=resp["tap_request_id"],
            guitar_project_request_ids=resp["guitar_project_request_ids"],
        )


def GenTests(api):
    test_data = {
        "tap_request_id": "tap-id",
        "guitar_project_request_ids": ["guitar-project-id1", "guitar-project-id2"],
        "workspace": "test-ws",
        "change_num": 12345,
    }
    yield api.status_check.test("successful_tests") + api.fxt.launch(
        "test.launch tests", test_data=test_data
    )
    yield api.status_check.test("failed_tests", status="failure") + api.fxt.launch(
        "test.launch tests", test_data=test_data
    ) + api.fxt.monitor("test.monitor tests", success=False)
