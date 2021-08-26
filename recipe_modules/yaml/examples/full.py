# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# Produces an expectation file diff when run with Py3.
PYTHON_VERSION_COMPATIBILITY = "PY2"

DEPS = [
    "fuchsia/status_check",
    "fuchsia/yaml",
    "recipe_engine/json",
    "recipe_engine/path",
]


def RunSteps(api):
    api.yaml.parse_yaml(api.path["cleanup"].join("test.yaml"))
    api.yaml._traverse_json(["a", "b", {"c": "d"}], "c")
    api.yaml._traverse_json({"a": "b"}, "a")
    api.yaml._traverse_json({"a": "b", "e": {"c": "d"}}, "c")
    api.yaml.retrieve_field(api.path["cleanup"].join("test.yaml"), "a")
    api.yaml.retrieve_field(api.path["cleanup"].join("test2.yaml"), "a")


def GenTests(api):
    yield api.status_check.test("example")
    yield api.status_check.test("test_retrieve_field") + api.step_data(
        "load yaml [CLEANUP]/test2.yaml", stdout=api.json.output({"a": "b"})
    )
