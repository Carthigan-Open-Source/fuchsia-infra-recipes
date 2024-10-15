# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

from RECIPE_MODULES.fuchsia.testsharder.api import Shard, TestModifier

DEPS = [
    "fuchsia/testsharder",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = {
    "multiplied_tests": Property(kind=List(str), help="tests to multiply", default=()),
    "disabled_device_types": Property(
        kind=List(str), help="The device types to not return shards for", default=()
    ),
    "use_params_file": Property(
        kind=bool, help="Whether to use the params-file", default=False
    ),
}


def RunSteps(api, multiplied_tests, disabled_device_types, use_params_file):
    multiplier_unittests(api)
    should_skip_unittests()
    run_all_tests_unittests(api)

    modifiers = [TestModifier(name=t) for t in multiplied_tests]
    modifiers.extend(api.testsharder.affected_test_modifiers(multiplied_tests, 2))

    # Run the testsharder.
    shards = api.testsharder.execute(
        "shard test specs",
        testsharder_path="path/to/testsharder",
        build_dir=api.path.start_dir / "out",
        params_file=api.path.start_dir / "params-file" if use_params_file else None,
        max_shard_size=200,
        # It's actually invalid to pass both `target_test_count` and
        # `target_duration_secs` to the testshadder executable; we just do it
        # here for code coverage.
        target_test_count=200,
        target_duration_secs=10 * 60,
        per_test_timeout_secs=5 * 60,
        max_shards_per_env=8,
        modifiers=modifiers,
        output_file=api.path.start_dir / "leak_output_here",
        tags=("one-tag", "two-tag", "red-tag", "blue-tag"),
        use_affected_tests=True,
        affected_tests=["foo", "bar"],
        affected_tests_multiply_threshold=1,
        affected_tests_max_attempts=1,
        affected_only=True,
        product_bundle_name="core.x64",
        image_deps=True,
        hermetic_deps=True,
        pave=True,
        disabled_device_types=disabled_device_types,
        skip_unaffected_tests=True,
        per_shard_package_repos=True,
        cache_test_packages=True,
    )

    # pylint: disable=pointless-statement
    for shard in shards:
        shard.dimensions
        api.step.empty(str(shard.device_type))
        shard.os
        shard.targets_fuchsia
        if disabled_device_types:
            assert (
                shard.device_type not in disabled_device_types
            ), f"shard has OS: {shard.os} and device_type: {shard.device_type}"
    # pylint: enable=pointless-statement


def should_skip_unittests():
    shard1 = Shard(
        name="should not skip",
        tests=["test1"],
        dimensions={"os": "fuchsia"},
    )
    assert not shard1.should_skip

    shard2 = Shard(
        name="should skip",
        tests=["test1"],
        dimensions={"os": "fuchsia"},
        summary={
            "tests": {
                "test1": "PASSED",
            }
        },
    )
    assert shard2.should_skip


def run_all_tests_unittests(api):
    cases = {
        """
        [tag] Arbitrary commit message

        This change should not run all tests.
        """: False,
        """
        [tag] Another random commit

        This change also shouldn't run all tests.

        Run-All-Tests: False
        """: False,
        """
        [tag] Test all the things

        This change should run all tests.

        Run-All-Tests: True
        """: True,
        """
        [tag] Test all the things (no space)

        This change should run all tests as well.

        Run-All-Tests:True
        """: True,
    }
    for commit_msg, want in cases.items():
        got = api.testsharder.should_run_all_tests(commit_msg)
        assert (
            got == want
        ), f"should_run_all_tests({commit_msg}) failed, got {got}, want {want}"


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
            TestModifier("testsharder_tests", "linux", 5, 0),
        ],
        # Equals instead of colon
        """MULTIPLY = `[
        {
          "name": "testsharder_tests",
          "os": "linux",
          "total_runs": 5
        }
      ]`""": [
            TestModifier("testsharder_tests", "linux", 5, 0),
        ],
        # No total_runs or os
        """MULTIPLY = `[
        {
          "name": "testsharder_tests",
        }
      ]`""": [
            TestModifier("testsharder_tests", "", 0, 0),
        ],
        # Custom max_matches
        """MULTIPLY = `[
        {
          "name": "testsharder_tests",
          "max_matches": 100
        }
      ]`""": [
            TestModifier("testsharder_tests", max_matches=100),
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
            TestModifier("testsharder_tests", "linux", 123, 0),
        ],
        # Titlecase "Multiply"
        "Multiply: testsharder_tests (linux): 123": [
            TestModifier("testsharder_tests", "linux", 123, 0),
        ],
        # No total_runs
        "Multiply: testsharder_tests (linux)": [
            TestModifier("testsharder_tests", "linux", 0, 0),
        ],
        # No os
        "Multiply: testsharder_tests: 5": [
            TestModifier("testsharder_tests", "", 5, 0),
        ],
        # No space between colon and runs
        "Multiply: testsharder_tests:5": [
            TestModifier("testsharder_tests", "", 5, 0),
        ],
        # No space between colon and runs with os
        "Multiply: testsharder_tests (linux):5": [
            TestModifier("testsharder_tests", "linux", 5, 0),
        ],
        # No total_runs or os
        "Multiply: testsharder_tests": [TestModifier("testsharder_tests", "", 0, 0)],
        # Non-letter characters in name
        "Multiply: fuchsia-pkg://fuchsia.com/tests/foo-test": [
            TestModifier("fuchsia-pkg://fuchsia.com/tests/foo-test", "", 0, 0),
        ],
        # Non-letter characters in name with count
        "Multiply: fuchsia-pkg://fuchsia.com/tests/foo-test: 123": [
            TestModifier("fuchsia-pkg://fuchsia.com/tests/foo-test", "", 123, 0),
        ],
        # Non-letter characters in name with os and count
        "Multiply: fuchsia-pkg://fuchsia.com/tests/foo-test (linux): 123": [
            TestModifier("fuchsia-pkg://fuchsia.com/tests/foo-test", "linux", 123, 0),
        ],
        # Multiple tests on one line
        "Multiply: testsharder_tests, other_tests": [
            TestModifier("testsharder_tests", "", 0, 0),
            TestModifier("other_tests", "", 0, 0),
        ],
        # Multiple tests on one line with fields set and a trailing comma
        "Multiply: testsharder_tests (linux), other_tests: 456,": [
            TestModifier("testsharder_tests", "linux", 0, 0),
            TestModifier("other_tests", "", 456, 0),
        ],
        # Multiple lines
        """
      Multiply: testsharder_tests, foo_tests
      Multiply: other_tests: 123
      """: [
            TestModifier("testsharder_tests", "", 0, 0),
            TestModifier("foo_tests", "", 0, 0),
            TestModifier("other_tests", "", 123, 0),
        ],
        # Invalid multiplier
        "Multiply: (foo), testsharder_tests": api.step.StepFailure,
    }
    for multiply_input, expected_result in cases.items():
        try:
            multipliers = api.testsharder.extract_multipliers(multiply_input)
        except Exception as e:
            if not issubclass(expected_result, Exception):  # pragma: no cover
                raise
            assert isinstance(
                e, expected_result
            ), f"bad exception {type(e)}, expected {expected_result}"
        else:
            assert (
                multipliers == expected_result
            ), f"{multipliers!r} != {expected_result!r}"


def GenTests(api):
    def shards_data(name="shard test specs", multiply=False, no_tests=False):
        shards = [
            api.testsharder.shard(
                name="QEMU",
                tests=["test1"],
                dimensions=dict(device_type="QEMU"),
                service_account="myacct@example.iam.gserviceaccount.com",
            ),
            api.testsharder.shard(
                name="Linux",
                tests=["test2"],
                dimensions=dict(os="Linux"),
            ),
            api.testsharder.shard(
                name="NUC-netboot",
                tests=["test2"],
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
                    tests=["test1"] * 2,
                    dimensions=dict(device_type="QEMU"),
                    service_account="myacct@example.iam.gserviceaccount.com",
                ),
                api.testsharder.shard(
                    name="Linux - test2",
                    tests=["test2"] * 2,
                    dimensions=dict(os="Linux"),
                ),
            ]
        if no_tests:
            shards.append(
                api.testsharder.shard(
                    name="QEMU-2",
                    tests=[],
                    dimensions=dict(device_type="QEMU"),
                )
            )
        return api.testsharder.execute(step_name=name, shards=shards) + api.properties(
            **properties
        )

    yield (
        api.test("basic")
        + api.properties(disabled_device_types=["NUC"], use_params_file=True)
        + shards_data()
    )

    yield (
        api.test("failure", status="FAILURE")
        + api.step_data(
            "shard test specs",
            api.raw_io.stream_output_text("something went wrong", stream="stderr"),
            retcode=1,
        )
    )

    yield api.test("shard_with_multiplied_tests") + shards_data(multiply=True)

    yield api.test("no_tests", status="FAILURE") + shards_data(no_tests=True)
