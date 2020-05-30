# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

from RECIPE_MODULES.fuchsia.testsharder.api import TestMultiplier

DEPS = [
    "fuchsia/status_check",
    "fuchsia/testsharder",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = {
    "multiplied_tests": Property(kind=List(str), help="tests to multiply", default=()),
}


def RunSteps(api, multiplied_tests):
    multiplier_unittests(api)

    # Run the testsharder.
    shards = api.testsharder.execute(
        "shard test specs",
        testsharder_path="path/to/testsharder",
        build_dir=api.path["start_dir"].join("out"),
        # It's actually invalid to pass both `max_shard_size` and
        # `target_duration_secs` to the testshadder executable; we just do it
        # here for code coverage.
        max_shard_size=200,
        target_duration_secs=10 * 60,
        max_shards_per_env=8,
        mode="restricted",
        multipliers=[TestMultiplier(t, "", 0) for t in multiplied_tests],
        output_file=api.path["start_dir"].join("leak_output_here"),
        tags=("one-tag", "two-tag", "red-tag", "blue-tag"),
    )

    # One may access a number of different aspects of the shard easily as it is a
    # Python object.
    # pylint: disable=pointless-statement
    for shard in shards:
        shard.name
        shard.deps
        # One may access all of the underlying swarming dimensions...
        shard.dimensions
        # ...or any of them individually.
        shard.device_type
        shard.os
        shard.any_swarming_dimension
        shard.targets_fuchsia
    # pylint: enable=pointless-statement


def multiplier_unittests(api):
    cases = {
        # Raw JSON
        """MULTIPLY: `[
        {
          "name": "testsharder_tests",
          "os": "linux",
          "total_runs": 5
        }
      ]`""": [
            TestMultiplier("testsharder_tests", "linux", 5),
        ],
        # Equals instead of colon
        """MULTIPLY = `[
        {
          "name": "testsharder_tests",
          "os": "linux",
          "total_runs": 5
        }
      ]`""": [
            TestMultiplier("testsharder_tests", "linux", 5),
        ],
        # No total_runs or os
        """MULTIPLY = `[
        {
          "name": "testsharder_tests",
        }
      ]`""": [
            TestMultiplier("testsharder_tests", "", 0),
        ],
        # Invalid field names
        """MULTIPLY: `[
        {
          "name": "sometest",
          "foo": "testsharder_tests",
          "bar": "linux",
        }
      ]`""": api.step.StepFailure,
        # Friendly format
        "MULTIPLY: testsharder_tests (linux): 123": [
            TestMultiplier("testsharder_tests", "linux", 123),
        ],
        # Titlecase "Multiply"
        "Multiply: testsharder_tests (linux): 123": [
            TestMultiplier("testsharder_tests", "linux", 123),
        ],
        # No total_runs
        "Multiply: testsharder_tests (linux)": [
            TestMultiplier("testsharder_tests", "linux", 0),
        ],
        # No os
        "Multiply: testsharder_tests: 5": [TestMultiplier("testsharder_tests", "", 5),],
        # No total_runs or os
        "Multiply: testsharder_tests": [TestMultiplier("testsharder_tests", "", 0),],
        # Non-letter characters in name
        "Multiply: fuchsia-pkg://fuchsia.com/tests/foo-test": [
            TestMultiplier("fuchsia-pkg://fuchsia.com/tests/foo-test", "", 0),
        ],
        # Non-letter characters in name with count
        "Multiply: fuchsia-pkg://fuchsia.com/tests/foo-test: 123": [
            TestMultiplier("fuchsia-pkg://fuchsia.com/tests/foo-test", "", 123),
        ],
        # Non-letter characters in name with os and count
        "Multiply: fuchsia-pkg://fuchsia.com/tests/foo-test (linux): 123": [
            TestMultiplier("fuchsia-pkg://fuchsia.com/tests/foo-test", "linux", 123),
        ],
        # Multiple tests on one line
        "Multiply: testsharder_tests, other_tests": [
            TestMultiplier("testsharder_tests", "", 0),
            TestMultiplier("other_tests", "", 0),
        ],
        # Multiple tests on one line with fields set and a trailing comma
        "Multiply: testsharder_tests (linux), other_tests: 456,": [
            TestMultiplier("testsharder_tests", "linux", 0),
            TestMultiplier("other_tests", "", 456),
        ],
        # Multiple lines
        """
      Multiply: testsharder_tests, foo_tests
      Multiply: other_tests: 123
      """: [
            TestMultiplier("testsharder_tests", "", 0),
            TestMultiplier("foo_tests", "", 0),
            TestMultiplier("other_tests", "", 123),
        ],
        # Invalid multiplier
        "Multiply: (foo), testsharder_tests": api.step.StepFailure,
    }
    for multiply_input, expected_result in cases.items():
        try:
            multipliers = api.testsharder.extract_multipliers(multiply_input)
        except Exception as e:
            assert isinstance(e, expected_result), "bad exception %s, expected %s" % (
                type(e),
                expected_result,
            )
        else:
            assert multipliers == expected_result, "%r != %r" % (
                multipliers,
                expected_result,
            )


def GenTests(api):
    def step_data(name="shard test specs", multiply=False, stdout=None):
        shards = [
            api.testsharder.shard(
                name="QEMU",
                tests=[api.testsharder.test("test1")],
                dimensions=dict(device_type="QEMU"),
                service_account="myacct@example.iam.gserviceaccount.com",
            ),
            api.testsharder.shard(
                name="Linux",
                tests=[api.testsharder.test("test2", os="linux")],
                dimensions=dict(os="Linux"),
            ),
            api.testsharder.shard(
                name="NUC-netboot",
                tests=[api.testsharder.test("test2", os="linux")],
                dimensions=dict(device_type="NUC"),
                netboot=True,
            ),
        ]
        properties = {}
        if multiply:
            properties["multiplied_tests"] = ["test1", "test2"]
            shards += [
                api.testsharder.shard(
                    name="QEMU - test1",
                    tests=[api.testsharder.test("test1") for _ in range(2)],
                    dimensions=dict(device_type="QEMU"),
                    service_account="myacct@example.iam.gserviceaccount.com",
                ),
                api.testsharder.shard(
                    name="Linux - test2",
                    tests=[api.testsharder.test("test2", os="linux") for _ in range(2)],
                    dimensions=dict(os="Linux"),
                ),
            ]
        return api.testsharder.execute(
            step_name=name, shards=shards, stdout=stdout
        ) + api.properties(**properties)

    yield (api.status_check.test("basic") + step_data(stdout="success"))

    yield (
        api.status_check.test("shard_with_multiplied_tests") + step_data(multiply=True)
    )
