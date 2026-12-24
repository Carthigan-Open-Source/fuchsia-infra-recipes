# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import itertools
import json
import urllib
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, post_process_inputs, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb,
    builder_common as builder_common_pb,
    common as common_pb,
    project_config as bb_pb,
)
from PB.go.chromium.org.luci.milo.proto.projectconfig import project as milo_pb
from PB.recipe_engine import result as result_pb
from PB.recipes.fuchsia.bisector import InputProperties

from RECIPE_MODULES.fuchsia import (
    bisector as bisector_module,
    builder_state as builder_state_module,
    builder_status as builder_status_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    json as json_module,
    luci_config as luci_config_module,
    properties as properties_module,
)

_FUCHSIA = "https://fuchsia.googlesource.com/fuchsia"
PROPERTIES = InputProperties


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    bisector: bisector_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    bisector: bisector_module.TEST_API
    buildbucket: buildbucket_module.TEST_API
    builder_state: builder_state_module.TEST_API
    builder_status: builder_status_module.TEST_API
    json: json_module.TEST_API
    luci_config: luci_config_module.TEST_API
    properties: properties_module.TEST_API


def RunSteps(api: DEPS, props: InputProperties) -> result_pb.RawResult:
    return api.bisector(props.bisector_options)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def test(name: str, **kwargs: Any) -> recipe_test_api.TestData:
        return api.test(
            name,
            api.buildbucket.ci_build(project="fuchsia"),
            **kwargs,
        )

    def buildbucket_config(buckets: Sequence[bb_pb.Bucket]) -> bb_pb.BuildbucketCfg:
        cfg = bb_pb.BuildbucketCfg()
        cfg.buckets.extend(buckets)
        return cfg

    def bucket_config(
        name: str,
        *builders: bb_pb.BuilderConfig,
    ) -> bb_pb.Bucket:
        cfg = bb_pb.Bucket(name=name)
        cfg.swarming.builders.extend(builders)
        return cfg

    def builder_config(
        name: str,
        bisect: bool = True,
        properties: bool = True,
    ) -> bb_pb.BuilderConfig:
        props = {"do_not_bisect": not bisect}

        kwargs = {"name": name}
        if properties:
            kwargs["properties"] = json.dumps(props)

        return bb_pb.BuilderConfig(**kwargs)

    def milo_config(
        consoles: Sequence[milo_pb.Console],
    ) -> milo_pb.Project:
        milo_cfg = milo_pb.Project(
            consoles=consoles,
        )
        return milo_cfg

    def console(
        name: str,
        *builder_names: str,
    ) -> milo_pb.Console:
        builders = [milo_pb.Builder(name=name) for name in builder_names]
        return milo_pb.Console(id=name, builders=builders)

    def mock_buildbucket_config(*buckets: bb_pb.Bucket) -> recipe_test_api.TestData:
        return api.luci_config.mock_config(
            project="fuchsia",
            config_name="cr-buildbucket.cfg",
            data=buildbucket_config(buckets),
        )

    def mock_milo_config(*consoles: milo_pb.Console) -> recipe_test_api.TestData:
        return api.luci_config.mock_config(
            "fuchsia",
            "luci-milo.cfg",
            milo_config(consoles),
        )

    def excluding_bucket(
        bucket: str, num: int | None = None
    ) -> recipe_test_api.TestData:
        result = api.post_check(post_process.MustRun, f"excluding.{bucket}")
        if num:
            result += api.post_check(
                post_process.MustRun,
                f"excluding.{bucket}.{num} builders",
            )
        return result

    def including_bucket(bucket: str) -> recipe_test_api.TestData:
        return api.post_check(post_process.MustRun, bucket)

    def excluding_builder(bucket: str, num: int) -> recipe_test_api.TestData:
        return api.post_check(
            post_process.MustRun,
            f"{bucket}.excluded {num}",
        )

    def including_builder(bucket: str, num: int) -> recipe_test_api.TestData:
        return api.post_check(
            post_process.MustRun,
            f"{bucket}.included {num}",
        )

    def build_status(
        *statuses: str,
        spacing: int = 5,
        prefix: str = "",
        remote: str | None | Sequence[str | None] = _FUCHSIA,
    ) -> recipe_test_api.TestData:
        step_name = None
        if prefix:
            step_name = f"{prefix}.buildbucket.search"

        remotes: Iterator[str | None]
        if isinstance(remote, (str, type(None))):
            remotes = itertools.cycle([remote])
        else:
            remotes = itertools.cycle(remote)

        builds = []
        for i, (status, rem) in enumerate(zip(statuses, remotes, strict=False)):
            commit = api.bisector.commit40(spacing * i)
            if "-" in status:
                commit = api.bisector.commit40(int(status.split("-")[1]))
                status = status.split("-")[0]

            build = getattr(api.builder_status, status)()

            if rem:
                parsed = urllib.parse.urlparse(rem)
                build.input.gitiles_commit.id = commit
                build.input.gitiles_commit.ref = "refs/heads/main"
                build.input.gitiles_commit.host = parsed.netloc
                build.input.gitiles_commit.project = parsed.path.lstrip("/")

            builds.append(build)

        return api.buildbucket.simulated_search_results(
            builds,
            step_name=step_name,
        )

    def assert_count_too_low(prefix: str) -> recipe_test_api.TestData:
        return api.post_check(post_process.MustRun, f"{prefix}.count too low")

    def assert_do_not_bisect(prefix: str) -> recipe_test_api.TestData:
        return api.post_check(post_process.MustRun, f"{prefix}.do not bisect")

    def assert_no_properties(prefix: str) -> recipe_test_api.TestData:
        return api.post_check(post_process.MustRun, f"{prefix}.no properties")

    def assert_no_remote(prefix: str) -> recipe_test_api.TestData:
        return api.post_check(post_process.MustRun, f"{prefix}.no remote")

    def assert_skip_no_recent_passes(prefix: str) -> recipe_test_api.TestData:
        return api.post_check(
            post_process.MustRun,
            f"{prefix}.no recent passes",
        )

    def assert_too_many_infra_failures(prefix: str) -> recipe_test_api.TestData:
        return api.post_check(
            post_process.MustRun,
            f"{prefix}.too many infra failures",
        )

    def assert_no_need_to_bisect(prefix: str) -> recipe_test_api.TestData:
        return api.post_check(
            post_process.MustRun,
            f"{prefix}.no need to bisect",
        )

    def assert_already_attributed(prefix: str) -> recipe_test_api.TestData:
        return api.post_check(
            post_process.MustRun,
            f"{prefix}.already attributed",
        )

    def assert_picked(prefix: str, i: int) -> recipe_test_api.TestData:
        return api.post_check(post_process.MustRun, f"{prefix}.picked.{i}")

    def assert_already_scheduled(prefix: str) -> recipe_test_api.TestData:
        return api.post_check(
            post_process.MustRun,
            f"{prefix}.already scheduled",
        )

    def assert_scheduling(prefix: str) -> recipe_test_api.TestData:
        return api.post_check(post_process.MustRun, f"{prefix}.scheduling")

    def assert_launching(n: int, dry_run: bool = False) -> recipe_test_api.TestData:
        launch = "dry-run, not launching builds" if dry_run else "launch"
        return api.post_check(post_process.MustRun, f"{launch}.{n} requests")

    def assert_buildbucket_scheduled() -> recipe_test_api.TestData:
        return api.post_check(
            post_process.MustRun,
            "launch.buildbucket.schedule",
        )

    def assert_nothing_to_launch() -> recipe_test_api.TestData:
        return api.post_check(
            post_process.MustRun,
            "nothing to launch",
        )

    def assert_dry_run() -> recipe_test_api.TestData:
        return api.post_check(
            post_process.MustRun,
            "dry-run, not launching builds",
        )

    def drop_expectations_must_be_last() -> recipe_test_api.TestData:
        # No need for expectation files, everything of note here is tested by
        # assertions. This must be the last thing added to the test.
        return api.post_process(post_process.DropExpectation)

    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        return (
            api.properties(
                InputProperties(bisector_options=api.bisector.options(**kwargs))
            )
            + api.bisector.in_bisection()
        )

    yield (
        test("default-ci-only")
        + properties()
        + mock_buildbucket_config(
            bucket_config(
                "try",
                builder_config("foo"),
                builder_config("bar"),
                builder_config("baz"),
            )
        )
        + excluding_bucket("try")
        + assert_nothing_to_launch()
        + drop_expectations_must_be_last()
    )

    yield (
        test("ci-only")
        + properties(included_buckets=("*.ci", "ci"))
        + mock_buildbucket_config(
            bucket_config(
                "try",
                builder_config("foo"),
                builder_config("bar"),
                builder_config("baz"),
            ),
        )
        + excluding_bucket("try", 3)
        + assert_nothing_to_launch()
        + drop_expectations_must_be_last()
    )

    yield (
        test("ignore-abc")
        + properties(
            included_buckets=("*.ci", "ci"),
            excluded_buckets=("abc.*"),
        )
        + mock_buildbucket_config(
            bucket_config(
                "abc.ci",
                builder_config("foo"),
                builder_config("bar"),
                builder_config("baz"),
            )
        )
        + excluding_bucket("abc.ci", 3)
        + assert_nothing_to_launch()
        + drop_expectations_must_be_last()
    )

    yield (
        test("donotbisect")
        + properties()
        + mock_buildbucket_config(
            bucket_config(
                "abc.ci",
                builder_config("foo", bisect=False),
                builder_config("bar"),
                builder_config("baz"),
            )
        )
        + including_bucket("abc.ci")
        + build_status("passed", prefix="abc.ci.bar", spacing=5)
        + build_status("passed", prefix="abc.ci.baz", spacing=5)
        + including_builder("abc.ci", 2)
        + excluding_builder("abc.ci", 1)
        + assert_do_not_bisect("abc.ci.foo")
        + drop_expectations_must_be_last()
    )

    yield (
        test("repo_noprops")
        + mock_buildbucket_config(
            bucket_config(
                "abc.ci",
                builder_config("repo"),
                builder_config("noprops", properties=False),
            )
        )
        + including_bucket("abc.ci")
        + assert_no_properties("abc.ci.noprops")
        + excluding_builder("abc.ci", 2)
        + assert_nothing_to_launch()
        + drop_expectations_must_be_last()
    )

    yield (
        test("noremote")
        + mock_buildbucket_config(bucket_config("abc.ci", builder_config("foo")))
        + including_bucket("abc.ci")
        + build_status("passed", prefix="abc.ci.foo", remote=None)
        + assert_no_remote("abc.ci.foo")
        + excluding_builder("abc.ci", 1)
        + assert_nothing_to_launch()
        + drop_expectations_must_be_last()
    )

    yield (
        test("count_too_low")
        + mock_buildbucket_config(bucket_config("abc.ci", builder_config("foo")))
        + including_bucket("abc.ci")
        + build_status(
            "failure",
            "failure",
            "failure",
            "failure",
            "failure",
            "failure",
            "passed",
            prefix="abc.ci.foo",
            remote=[None] * 6 + [_FUCHSIA],
        )
        + assert_count_too_low("abc.ci.foo")
        + excluding_builder("abc.ci", 1)
        + assert_nothing_to_launch()
        + drop_expectations_must_be_last()
    )

    yield (
        test("no_recent_passes")
        + properties()
        + mock_buildbucket_config(
            bucket_config(
                "abc.ci",
                builder_config("foo"),
            )
        )
        + including_bucket("abc.ci")
        + including_builder("abc.ci", 1)
        + build_status(
            "failure",
            "failure",
            "failure",
            prefix="abc.ci.foo",
            spacing=5,
        )
        + assert_skip_no_recent_passes("abc.ci.foo")
        + assert_nothing_to_launch()
        + drop_expectations_must_be_last()
    )

    yield (
        test("less_than_failed_builds_threshold")
        + properties(failed_builds_threshold=3)
        + mock_buildbucket_config(
            bucket_config(
                "abc.ci",
                builder_config("foo"),
                builder_config("bar"),
            ),
        )
        + including_bucket("abc.ci")
        + including_builder("abc.ci", 2)
        + build_status(
            "failure",
            "failure",
            "failure",
            "passed",
            prefix="abc.ci.foo",
            spacing=5,
        )
        + build_status(
            "failure",
            "failure",
            "passed",
            prefix="abc.ci.bar",
            spacing=10,
        )
        + assert_picked("abc.ci.foo", 12)
        + assert_scheduling("abc.ci.foo")
        + assert_no_need_to_bisect("abc.ci.bar")
        + assert_launching(1)
        + assert_buildbucket_scheduled()
        + drop_expectations_must_be_last()
    )

    yield (
        test("recent_passes_gaps")
        + mock_buildbucket_config(
            bucket_config(
                "abc.ci",
                builder_config("foo"),
                builder_config("bar"),
            ),
        )
        + including_bucket("abc.ci")
        + including_builder("abc.ci", 2)
        + build_status(
            "failure",
            "failure",
            "passed",
            prefix="abc.ci.foo",
            spacing=5,
        )
        + build_status(
            "failure",
            "failure",
            "passed",
            prefix="abc.ci.bar",
            spacing=10,
        )
        + assert_picked("abc.ci.foo", 7)
        + assert_scheduling("abc.ci.foo")
        + assert_picked("abc.ci.bar", 15)
        + assert_scheduling("abc.ci.bar")
        + assert_launching(2)
        + assert_buildbucket_scheduled()
        + drop_expectations_must_be_last()
    )

    yield (
        test("recent_passes_gaps_consoles")
        + properties(consoles=["global_ci", "global_try"])
        + mock_buildbucket_config(
            bucket_config(
                "abc.ci",
                builder_config("foo"),
                builder_config("bar"),
            ),
            bucket_config(
                "global.ci",
                builder_config("foo1"),
                builder_config("foo2"),
            ),
            bucket_config("ci", builder_config("foo2")),
            bucket_config("global.try", builder_config("foo1")),
            bucket_config("try", builder_config("foo2")),
        )
        + mock_milo_config(
            console(
                "global_ci",
                "buildbucket/luci.fuchsia.global.ci/foo1",
                "buildbucket/luci.fuchsia.ci/foo2",
            ),
            console(
                "global_try",
                "buildbucket/luci.fuchsia.global.try/foo1",
                "buildbucket/luci.fuchsia.try/foo2",
            ),
        )
        + build_status(
            "failure",
            "failure",
            "passed",
            prefix="global_ci.global.ci/foo1",
            spacing=5,
        )
        + build_status(
            "failure",
            "failure",
            "passed",
            prefix="global_ci.ci/foo2",
            spacing=10,
        )
        + build_status(
            "passed",
            prefix="global_try.try/foo2",
        )
        + assert_picked("global_ci.global.ci/foo1", 7)
        + assert_scheduling("global_ci.global.ci/foo1")
        + assert_picked("global_ci.ci/foo2", 15)
        + assert_scheduling("global_ci.ci/foo2")
        + assert_no_need_to_bisect("global_try.try/foo2")
        + assert_launching(2)
        + assert_buildbucket_scheduled()
        + drop_expectations_must_be_last()
    )

    yield (
        test("recent_passes_already_scheduled")
        + mock_buildbucket_config(
            bucket_config(
                "abc.ci",
                builder_config("foo"),
                builder_config("bar"),
            )
        )
        + including_bucket("abc.ci")
        + including_builder("abc.ci", 2)
        + build_status(
            "scheduled-7",
            "failure",
            "passed",
            prefix="abc.ci.foo",
            spacing=5,
        )
        + build_status(
            "running-15",
            "failure",
            "passed",
            prefix="abc.ci.bar",
            spacing=10,
        )
        + assert_picked("abc.ci.foo", 7)
        + assert_already_scheduled("abc.ci.foo")
        + assert_picked("abc.ci.bar", 15)
        + assert_already_scheduled("abc.ci.bar")
        + assert_nothing_to_launch()
        + drop_expectations_must_be_last()
    )

    yield (
        test("recent_passes_nogaps")
        + mock_buildbucket_config(
            bucket_config(
                "abc.ci",
                builder_config("foo"),
                builder_config("bar"),
            )
        )
        + including_bucket("abc.ci")
        + including_builder("abc.ci", 2)
        + build_status(
            "failure",
            "failure",
            "passed",
            prefix="abc.ci.foo",
            spacing=1,
        )
        + build_status(
            "failure",
            "failure",
            "passed",
            prefix="abc.ci.bar",
            spacing=1,
        )
        + assert_already_attributed("abc.ci.foo")
        + assert_already_attributed("abc.ci.bar")
        + api.post_check(post_process.DoesNotRun, "abc.ci.foo.check topic")
        + assert_nothing_to_launch()
        + drop_expectations_must_be_last()
    )

    yield (
        test("dry_run")
        + properties(dry_run=True)
        + mock_buildbucket_config(
            bucket_config(
                "abc.ci",
                builder_config("foo"),
                builder_config("bar"),
            )
        )
        + including_bucket("abc.ci")
        + including_builder("abc.ci", 2)
        + build_status(
            "failure",
            "failure",
            "passed",
            prefix="abc.ci.foo",
            spacing=40,
        )
        + build_status(
            "failure",
            "failure",
            "passed",
            prefix="abc.ci.bar",
            spacing=20,
        )
        + assert_picked("abc.ci.foo", 60)
        + assert_scheduling("abc.ci.foo")
        + assert_picked("abc.ci.bar", 30)
        + assert_scheduling("abc.ci.bar")
        + assert_launching(2, dry_run=True)
        + assert_dry_run()
        + drop_expectations_must_be_last()
    )

    yield (
        test("infra_failures")
        + mock_buildbucket_config(
            bucket_config(
                "abc.ci",
                builder_config("foo"),
                builder_config("bar"),
            )
        )
        + including_bucket("abc.ci")
        + including_builder("abc.ci", 2)
        + build_status(
            "infra_failure",
            "infra_failure",
            "infra_failure",
            "infra_failure",
            "infra_failure",
            "infra_failure",
            "passed",
            prefix="abc.ci.foo",
            spacing=5,
        )
        + build_status(
            "infra_failure",
            "infra_failure",
            "passed",
            prefix="abc.ci.bar",
            spacing=5,
        )
        + assert_too_many_infra_failures("abc.ci.foo")
        + assert_no_need_to_bisect("abc.ci.bar")
        + drop_expectations_must_be_last()
    )

    def builder_state(running: int, completed: int) -> recipe_test_api.TestData:
        running_ids = range(10000, 10000 + running)
        completed_ids = range(20000, 20000 + completed)

        result = api.builder_state(
            {
                "triggered_builds": list(running_ids) + list(completed_ids),
            },
        )

        builds: list[build_pb.Build] = []
        for i, bbid in enumerate(running_ids):
            build = build_pb.Build(id=bbid)
            if i % 2:
                build.status = common_pb.SCHEDULED
            else:
                build.status = common_pb.STARTED
            builds.append(build)

        for i, bbid in enumerate(completed_ids):
            build = build_pb.Build(id=bbid)
            if i % 4 == 0:
                build.status = common_pb.SUCCESS
            elif i % 4 == 1:
                build.status = common_pb.FAILURE
            elif i % 4 == 2:
                build.status = common_pb.INFRA_FAILURE
            else:
                build.status = common_pb.CANCELED
            builds.append(build)

        result += api.buildbucket.simulated_get_multi(builds)
        return result

    def assert_max_triggered_builds() -> recipe_test_api.TestData:
        return api.post_check(post_process.MustRun, "max triggered builds")

    def assert_truncated_requests(n: int) -> recipe_test_api.TestData:
        return api.post_check(post_process.MustRun, f"truncated {n} requests")

    yield (
        test("too_many_running")
        + properties(max_triggered_builds=10)
        + builder_state(running=10, completed=10)
        + assert_max_triggered_builds()
        + drop_expectations_must_be_last()
    )

    yield (
        test("too_many_to_launch")
        + properties(max_triggered_builds=10)
        + builder_state(running=9, completed=1)
        + mock_buildbucket_config(
            bucket_config(
                "abc.ci",
                builder_config("foo"),
                builder_config("bar"),
            )
        )
        + including_bucket("abc.ci")
        + including_builder("abc.ci", 2)
        + build_status(
            "failure",
            "failure",
            "passed",
            prefix="abc.ci.foo",
            spacing=5,
        )
        + build_status(
            "failure",
            "failure",
            "passed",
            prefix="abc.ci.bar",
            spacing=10,
        )
        + assert_scheduling("abc.ci.foo")
        + assert_scheduling("abc.ci.bar")
        + assert_truncated_requests(1)
        + assert_launching(1)
        + assert_buildbucket_scheduled()
        + drop_expectations_must_be_last()
    )

    def make_build(status: str, n: int) -> build_pb.Build:
        b = getattr(api.builder_status, status)()
        b.input.gitiles_commit.id = api.bisector.commit40(5 * n)
        b.input.gitiles_commit.ref = "refs/heads/main"
        b.input.gitiles_commit.host = "fuchsia.googlesource.com"
        b.input.gitiles_commit.project = "fuchsia"
        return b

    pass_build = make_build("passed", 0)
    pass_build.tags.add(key="user_agent", value="bisector")

    fail_build = make_build("failure", 1)

    yield (
        test("ignore_bisector_passes")
        + properties()
        + mock_buildbucket_config(
            bucket_config(
                "abc.ci",
                builder_config("foo"),
            )
        )
        + including_bucket("abc.ci")
        + including_builder("abc.ci", 1)
        + api.buildbucket.simulated_search_results(
            [pass_build, fail_build],
            step_name="abc.ci.foo.buildbucket.search",
        )
        + api.post_check(post_process.MustRun, "abc.ci.foo.no recent passes")
        + assert_nothing_to_launch()
        + drop_expectations_must_be_last()
    )

    build_already_triggered = build_pb.Build(
        id=12345,
        builder=builder_common_pb.BuilderID(
            project="fuchsia",
            bucket="abc.ci",
            builder="foo",
        ),
    )
    build_already_triggered.output.status = common_pb.STARTED

    yield (
        test("already_triggered")
        + properties()
        + api.builder_state(
            {
                "triggered_builds": [12345],
            }
        )
        + api.buildbucket.simulated_get_multi([build_already_triggered])
        + mock_buildbucket_config(
            bucket_config(
                "abc.ci",
                builder_config("foo"),
            )
        )
        + including_bucket("abc.ci")
        + api.post_check(
            post_process.MustRun,
            "abc.ci.foo.already has triggered build",
        )
        + assert_nothing_to_launch()
        + drop_expectations_must_be_last()
    )

    def topic_build_status(newest_pass: int = 20) -> recipe_test_api.TestData:
        # Lower index = newer commit; a build at index i includes commit i and
        # everything older. The oldest failure is at index 10 and the newest
        # pass defaults to index 20, so the initial pick is index 15.
        return (
            properties()
            + mock_buildbucket_config(bucket_config("abc.ci", builder_config("foo")))
            + build_status(
                "failure",
                "failure",
                f"passed-{newest_pass}",
                prefix="abc.ci.foo",
                spacing=10,
            )
        )

    def change_lookup(topic: str | None) -> recipe_test_api.TestData:
        change = {"topic": topic} if topic else {}
        return api.step_data(
            "abc.ci.foo.check topic.get change",
            api.json.output([change]),
        )

    def topic_lookup(*indices: int) -> recipe_test_api.TestData:
        changes = [{"current_revision": api.bisector.commit40(i)} for i in indices]
        return change_lookup("my-topic") + api.step_data(
            "abc.ci.foo.check topic.get topic changes",
            api.json.output(changes),
        )

    def assert_gerrit_input(step: str, params: dict) -> recipe_test_api.TestData:
        return api.post_check(
            post_process.StepCommandContains,
            f"abc.ci.foo.check topic.{step}",
            ["-input", json.dumps({"params": params}, sort_keys=True)],
        )

    def assert_topic_summary(text: str) -> recipe_test_api.TestData:
        return api.post_check(
            post_process.StepSummaryEquals, "abc.ci.foo.check topic", text
        )

    def assert_topic_stop() -> recipe_test_api.TestData:
        def attributed(
            check: Callable[..., bool], steps: post_process.StepODict
        ) -> None:
            step = steps["abc.ci.foo.props"]
            assert isinstance(step, post_process_inputs.Step)
            builders = step.output_properties["builders"]
            check(builders["abc.ci"]["foo"]["attributed"] is True)

        return api.post_check(
            post_process.StepSummaryEquals,
            "abc.ci.foo.topic would be split",
            "every remaining pick would split topic 'my-topic'; not bisecting further",
        ) + api.post_check(attributed)

    yield (
        test("topic_lookup_error")
        + topic_build_status()
        + api.step_data("abc.ci.foo.check topic.get change", retcode=1)
        + api.step_data("abc.ci.foo.check topic.get change (2)", retcode=1)
        + assert_topic_summary("gerrit lookup failed, ignoring topics")
        + api.post_check(post_process.StepWarning, "abc.ci.foo.check topic")
        + api.post_check(post_process.StepWarning, "abc.ci.foo")
        + api.post_check(post_process.StepWarning, "abc.ci")
        + assert_picked("abc.ci.foo", 15)
        + assert_scheduling("abc.ci.foo")
        + drop_expectations_must_be_last()
    )

    yield (
        test("topic_none")
        + topic_build_status()
        + change_lookup(None)
        + assert_topic_summary("no topic")
        + api.post_check(
            post_process.DoesNotRun, "abc.ci.foo.check topic.get topic changes"
        )
        + assert_picked("abc.ci.foo", 15)
        + drop_expectations_must_be_last()
    )

    yield (
        test("topic_gerrit_queries")
        + topic_build_status()
        + topic_lookup()
        + assert_gerrit_input(
            "get change",
            {
                "q": (
                    f"commit:{api.bisector.commit40(15)} status:merged "
                    "project:fuchsia branch:main"
                ),
            },
        )
        + assert_gerrit_input(
            "get topic changes",
            {
                "o": ["CURRENT_REVISION"],
                "q": 'topic:"my-topic" status:merged project:fuchsia branch:main',
            },
        )
        + drop_expectations_must_be_last()
    )

    yield (
        test("topic_gerrit_query_escapes_quotes")
        + topic_build_status()
        + change_lookup('my"topic')
        + assert_gerrit_input(
            "get topic changes",
            {
                "o": ["CURRENT_REVISION"],
                "q": r'topic:"my\"topic" status:merged project:fuchsia branch:main',
            },
        )
        + drop_expectations_must_be_last()
    )

    yield (
        # 14 is not in the topic, so building 15 includes the whole topic.
        test("topic_pick_is_newest_in_topic")
        + topic_build_status()
        + topic_lookup(15, 16, 17)
        + assert_topic_summary("pick does not split topic 'my-topic'")
        + assert_picked("abc.ci.foo", 15)
        + drop_expectations_must_be_last()
    )

    yield (
        # 15 is not in the topic, so building 15 excludes the whole topic.
        test("topic_newer_than_pick")
        + topic_build_status()
        + topic_lookup(12, 13, 14)
        + assert_topic_summary("pick does not split topic 'my-topic'")
        + assert_picked("abc.ci.foo", 15)
        + drop_expectations_must_be_last()
    )

    yield (
        # 14 is 1 away from 15, while 19 is 4 away.
        test("topic_include_all")
        + topic_build_status()
        + topic_lookup(14, 15, 16, 17, 18)
        + assert_topic_summary(
            "moved pick from 15 to 14 to avoid splitting topic 'my-topic'"
        )
        + assert_picked("abc.ci.foo", 14)
        + drop_expectations_must_be_last()
    )

    yield (
        # 17 is 2 away from 15, while 12 is 3 away.
        test("topic_exclude_all")
        + topic_build_status()
        + topic_lookup(12, 13, 14, 15, 16)
        + assert_topic_summary(
            "moved pick from 15 to 17 to avoid splitting topic 'my-topic'"
        )
        + assert_picked("abc.ci.foo", 17)
        + drop_expectations_must_be_last()
    )

    yield (
        # 15 is the oldest commit in the topic (13, 14, 15). 16 is 1 away
        # from 15, while 13 is 2 away.
        test("topic_pick_is_oldest_in_topic")
        + topic_build_status()
        + topic_lookup(13, 14, 15)
        + assert_topic_summary(
            "moved pick from 15 to 16 to avoid splitting topic 'my-topic'"
        )
        + assert_picked("abc.ci.foo", 16)
        + drop_expectations_must_be_last()
    )

    yield (
        # A change whose current revision isn't in the fetched history and a
        # change with no current revision are ignored, leaving the run at
        # 14..16. 14 is 1 away from 15, while 17 is 2 away.
        test("topic_change_not_in_history")
        + topic_build_status()
        + change_lookup("my-topic")
        + api.step_data(
            "abc.ci.foo.check topic.get topic changes",
            api.json.output(
                [
                    {"current_revision": api.bisector.commit40(14)},
                    {"current_revision": api.bisector.commit40(15)},
                    {"current_revision": api.bisector.commit40(16)},
                    {"current_revision": "f" * 40},
                    {},
                ]
            ),
        )
        + assert_topic_summary(
            "moved pick from 15 to 14 to avoid splitting topic 'my-topic'"
        )
        + assert_picked("abc.ci.foo", 14)
        + drop_expectations_must_be_last()
    )

    yield (
        # The topic name is reused by changes at 3 and 150 that landed
        # separately. Only the run at 14..16 is considered; 14 is 1 away from
        # 15, while 17 is 2 away.
        test("topic_reused")
        + topic_build_status()
        + topic_lookup(3, 14, 15, 16, 150)
        + assert_topic_summary(
            "moved pick from 15 to 14 to avoid splitting topic 'my-topic'"
        )
        + assert_picked("abc.ci.foo", 14)
        + drop_expectations_must_be_last()
    )

    yield (
        # 14 and 16 are both 1 away from 15. On a tie, the whole run is
        # included.
        test("topic_tie")
        + topic_build_status()
        + topic_lookup(14, 15)
        + assert_topic_summary(
            "moved pick from 15 to 14 to avoid splitting topic 'my-topic'"
        )
        + assert_picked("abc.ci.foo", 14)
        + drop_expectations_must_be_last()
    )

    yield (
        # With the newest pass at 21, the pick is 15 and the run is 10..19.
        # 10 and 20 are both 5 away, but 10 is the oldest failure, so the range
        # filter rejects it and the whole run is excluded.
        test("topic_tie_outside_range")
        + topic_build_status(newest_pass=21)
        + topic_lookup(*range(10, 20))
        + assert_topic_summary(
            "moved pick from 15 to 20 to avoid splitting topic 'my-topic'"
        )
        + assert_picked("abc.ci.foo", 20)
        + drop_expectations_must_be_last()
    )

    yield (
        # 9 is always excluded and 25 is always included.
        test("topic_outside_both_ends")
        + topic_build_status()
        + topic_lookup(*range(9, 26))
        + assert_topic_stop()
        + assert_nothing_to_launch()
        + drop_expectations_must_be_last()
    )

    yield (
        # The only test where hi + 1 is exactly the newest pass: the run is
        # 10..19, so lo is the oldest failure (10) and hi + 1 is the newest
        # pass (20), and neither is a valid pick.
        test("topic_spans_range")
        + topic_build_status()
        + topic_lookup(*range(10, 20))
        + assert_topic_stop()
        + assert_nothing_to_launch()
        + drop_expectations_must_be_last()
    )

    def two_builder_topic_build_status() -> recipe_test_api.TestData:
        # Like topic_build_status(), but foo and bar both fail at the same
        # regression, so both pick index 15. foo is processed first.
        return (
            properties()
            + mock_buildbucket_config(
                bucket_config("abc.ci", builder_config("foo"), builder_config("bar"))
            )
            + build_status(
                "failure", "failure", "passed", prefix="abc.ci.foo", spacing=10
            )
            + build_status(
                "failure", "failure", "passed", prefix="abc.ci.bar", spacing=10
            )
        )

    yield (
        # bar reuses foo's lookups instead of querying Gerrit again.
        test("topic_lookups_cached_across_builders")
        + two_builder_topic_build_status()
        + topic_lookup(14, 15, 16, 17, 18)
        + api.post_check(post_process.DoesNotRun, "abc.ci.bar.check topic.get change")
        + api.post_check(
            post_process.DoesNotRun, "abc.ci.bar.check topic.get topic changes"
        )
        + api.post_check(
            post_process.StepSummaryEquals,
            "abc.ci.bar.check topic",
            "moved pick from 15 to 14 to avoid splitting topic 'my-topic'",
        )
        + assert_picked("abc.ci.foo", 14)
        + assert_picked("abc.ci.bar", 14)
        + drop_expectations_must_be_last()
    )

    yield (
        # foo's failed lookup isn't cached, so bar queries Gerrit itself.
        test("topic_lookup_error_not_cached")
        + two_builder_topic_build_status()
        + api.step_data("abc.ci.foo.check topic.get change", retcode=1)
        + api.step_data("abc.ci.foo.check topic.get change (2)", retcode=1)
        + api.step_data(
            "abc.ci.bar.check topic.get change",
            api.json.output([{"topic": "my-topic"}]),
        )
        + api.step_data(
            "abc.ci.bar.check topic.get topic changes",
            api.json.output(
                [{"current_revision": api.bisector.commit40(i)} for i in (14, 15)]
            ),
        )
        + assert_picked("abc.ci.foo", 15)
        + assert_picked("abc.ci.bar", 14)
        + drop_expectations_must_be_last()
    )
