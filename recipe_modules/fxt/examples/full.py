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
            tap_projects=["test-project1", "test-project2"],
            sdk_mode=True,
            presentation=presentation,
        )
        api.fxt.monitor(
            "monitor tests",
            tap_request_id=resp["tap_request_id"],
        )
        api.fxt.cleanup("cleanup workspace", workspace=resp["workspace"])

        api.fxt.use_staging_host = True
        api.fxt.monitor(
            "monitor tests using staging host",
            tap_request_id=resp["tap_request_id"],
        )


def GenTests(api):
    test_data = {
        "tap_request_id": "test-id",
        "workspace": "test-ws",
        "change_num": 12345,
    }
    yield api.status_check.test("successful_tests") + api.fxt.launch(
        "test.launch tests", test_data=test_data
    )
    yield api.status_check.test("failed_tests", status="failure") + api.fxt.launch(
        "test.launch tests", test_data=test_data
    ) + api.fxt.monitor("test.monitor tests", success=False)
