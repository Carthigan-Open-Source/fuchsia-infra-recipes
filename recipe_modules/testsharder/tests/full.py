# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.testsharder.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import testsharder as testsharder_module
from RECIPE_MODULES.fuchsia.testsharder.api import Shard, TestModifier
from RECIPE_MODULES.recipe_engine import (
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    path: path_module.API
    step: step_module.API
    testsharder: testsharder_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    testsharder: testsharder_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
    repeated string multiplied_tests = 1;
    bool test_on_gce = 2;
    uint32 random_order_in_shards_seed = 3;
    uint32 random_shard_partitioning_seed = 4;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    multiplier_unittests(api)
    should_skip_unittests()
    run_all_tests_unittests(api)

    modifiers = [TestModifier(name=t) for t in props.multiplied_tests]
    modifiers.extend(api.testsharder.affected_test_modifiers(props.multiplied_tests, 2))

    # Run the testsharder.
    shards = api.testsharder.execute(
        "shard test specs",
        testsharder_path="path/to/testsharder",
        build_dir=api.path.start_dir / "out",
        checkout_dir=api.path.start_dir,
        params_file=api.path.start_dir / "params-file",
        modifiers=modifiers,
        output_file=api.path.start_dir / "leak_output_here",
        use_affected_tests=True,
        affected_tests=["foo", "bar"],
        affected_tests_max_attempts=1,
        affected_only=True,
        skip_unaffected_tests=True,
        test_on_gce=props.test_on_gce,
        random_order_in_shards_seed=props.random_order_in_shards_seed,
        random_shard_partitioning_seed=props.random_shard_partitioning_seed,
    )

    for shard in shards:
        shard.dimensions  # noqa: B018
        api.step.empty(str(shard.device_type))
        shard.os  # noqa: B018
        shard.targets_fuchsia  # noqa: B018
        if not props.test_on_gce:
            assert shard.device_type != "GCE", (
                f"shard has device_type: {shard.device_type} but test_on_gce is False"
            )


def should_skip_unittests() -> None:
    shard1 = Shard(
        name="should not skip",
        skippable=False,
        env_name="fuchsia-x64",
        tests=["test1"],
        dimensions={"os": "fuchsia"},
        host_cpu="x64",
    )
    assert not shard1.should_skip

    shard2 = Shard(
        name="should skip",
        skippable=True,
        env_name="fuchsia-x64",
        tests=["test1"],
        dimensions={"os": "fuchsia"},
        host_cpu="x64",
        summary_if_skipped={
            "tests": [
                {
                    "name": "test1",
                    "result": "SKIP",
                }
            ],
        },
    )
    assert shard2.should_skip


def run_all_tests_unittests(api: DEPS) -> None:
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
        assert got == want, (
            f"should_run_all_tests({commit_msg}) failed, got {got}, want {want}"
        )


def multiplier_unittests(api: DEPS) -> None:
    cases = {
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
            assert isinstance(e, expected_result), (
                f"bad exception {type(e)}, expected {expected_result}"
            )
        else:
            assert multipliers == expected_result, (
                f"{multipliers!r} != {expected_result!r}"
            )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def shards_data(
        name: str = "shard test specs",
        multiply: bool = False,
        no_tests: bool = False,
        stats: Mapping[str, float] | None = None,
    ) -> recipe_test_api.TestData:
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
            api.testsharder.shard(
                name="GCE",
                tests=["test3"],
                dimensions=dict(device_type="GCE"),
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
        return api.testsharder.execute(
            step_name=name, shards=shards, testsharder_stats=stats
        ) + api.properties(InputProperties(**properties))

    yield (api.test("basic") + shards_data())

    yield (
        api.test("failure", status="FAILURE")
        + api.step_data(
            "shard test specs",
            api.raw_io.stream_output_text("something went wrong", stream="stderr"),
            retcode=1,
        )
    )

    # This tests multiple cases in one to reduce the number of expectation
    # files:
    #  * use of multiply=True
    #  * use of random_order_in_shards_seed
    #  * use of random_shard_partitioning_seed
    #  * custom testsharder_stats output
    yield (
        api.test("shard_with_multiplied_tests")
        + shards_data(
            multiply=True,
            stats={
                "longest_shard_duration_secs": 120.5,
                "longest_shard_duration_unrandomized_secs": 100.0,
                "random_shard_partitioning_jitter_percent": 15,
            },
        )
        + api.properties(
            InputProperties(
                random_order_in_shards_seed=12345,
                random_shard_partitioning_seed=54321,
            )
        )
    )

    yield api.test("no_tests", status="FAILURE") + shards_data(no_tests=True)
