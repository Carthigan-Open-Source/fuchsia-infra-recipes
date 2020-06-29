# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for closing the tree when builders in a specified Milo console fail."""

import attr

import collections
import datetime
import hashlib

from recipe_engine import post_process
from recipe_engine.recipe_api import Property

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.go.chromium.org.luci.buildbucket.proto import builder as builder_pb2
from PB.go.chromium.org.luci.buildbucket.proto import (
    builds_service as builds_service_pb2,
)
from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.go.chromium.org.luci.milo.api.config import project as milo_pb2
from PB.recipe_engine.result import RawResult


DEPS = [
    "fuchsia/luci_config",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/json",
    "recipe_engine/properties",
    "recipe_engine/python",
    "recipe_engine/step",
    "recipe_engine/time",
]

DEFAULT_GRACE_PERIOD = datetime.timedelta(hours=2)

PROPERTIES = {
    "project": Property(
        kind=str,
        help="LUCI project containing the specified Milo console.",
        default=None,
    ),
    "console_name": Property(kind=str, help="Name of the Milo console to check."),
    "concurrent_failures": Property(
        kind=int,
        help=(
            "Close the tree if this many builders in the console are red at the same "
            "time."
        ),
    ),
    "consecutive_failures": Property(
        kind=int,
        help=(
            "Close the tree if any builder in the console has failed this many times "
            "in a row."
        ),
    ),
    "grace_period_seconds": Property(
        kind=int,
        help=(
            "Don't close the tree if the last status change was more recent than this "
            "many seconds ago."
        ),
        default=int(DEFAULT_GRACE_PERIOD.total_seconds()),
    ),
    "tree_status_host": Property(
        kind=str,
        help="Close the tree hosted here (e.g. 'fuchsia-stem-status.appspot.com')",
    ),
    # It's not great that we pass around the password in plain text. If this
    # ever becomes an issue, we can start using the builder service account to
    # authenticate with the status page via proper Oauth.
    "tree_status_password": Property(
        kind=str, help="The password to use for closing the tree"
    ),
    # The full name of the monorail CIPD package is private so we have to pass
    # it in as a property.
    "monorail_cipd_package": Property(
        kind=str, help="Name of the CIPD package for the monorail CLI"
    ),
    "monorail_cipd_version": Property(
        kind=str,
        default="latest",
        help="Version of the CIPD package for the monorail CLI",
    ),
    "bug_components": Property(
        kind=list,
        default=(),
        help="Components to set for the monorail tree closure bug",
    ),
}

# The format used for the "date" field in HTTP responses from requests to the
# tree status page.
TREE_STATUS_DATE_FORMAT = "%Y-%m-%d %H:%M:%S.%f"


def RunSteps(
    api,
    project,
    console_name,
    concurrent_failures,
    consecutive_failures,
    grace_period_seconds,
    tree_status_host,
    tree_status_password,
    monorail_cipd_package,
    monorail_cipd_version,
    bug_components,
):
    grace_period = datetime.timedelta(seconds=grace_period_seconds)

    with api.context(infra_steps=True):
        if not _can_close_tree(api, tree_status_host, grace_period):
            # The tree is already closed or the status has been changed recently,
            # so its status shouldn't be set to closed again. So no need to even
            # check the builders; we'll just exit early.
            return RawResult(
                summary_markdown="tree is already closed or recently opened",
                status=common_pb2.SUCCESS,
            )

        console = api.luci_config.get_milo_console(console_name, project=project)
        assert console, "no console with name %r" % console_name

        with api.step.nest("check console health"):
            closure_reason = _get_tree_closure_reason(
                api, console, concurrent_failures, consecutive_failures
            )

        if not closure_reason:
            # Builders are green enough, so no need to close the tree.
            return RawResult(
                summary_markdown="console is healthy", status=common_pb2.SUCCESS
            )

        # Log the bug title so someone looking at the build results page can
        # understand why the builder is closing the tree.
        step = api.step(closure_reason.bug_title(), None)
        step.presentation.status = api.step.FAILURE

        monorail_path = api.cipd.ensure_tool(
            monorail_cipd_package, monorail_cipd_version
        )
        bug_link = _file_bug(api, monorail_path, closure_reason, bug_components)

        message = "Tree is closed: %s" % bug_link
        _close_tree(api, tree_status_host, tree_status_password, message)

        return RawResult(
            summary_markdown=closure_reason.bug_title(), status=common_pb2.FAILURE
        )


class TreeClosureReason(object):  # pragma: no cover
    def bug_title(self):
        raise NotImplementedError()

    def bug_description(self):
        raise NotImplementedError()


@attr.s
class ReasonConsecutiveFailures(TreeClosureReason):
    _builder = attr.ib(type=str)
    _failed_builds = attr.ib(type=[build_pb2.Build])

    def bug_title(self):
        return "%s failed %d times in a row" % (
            self._builder,
            len(self._failed_builds),
        )

    def bug_description(self):
        lines = [
            "The tree was closed because %s failed %d times in a row."
            % (self._builder, len(self._failed_builds)),
            "",
            "Failed builds:",
            "",
        ]
        lines.extend(["- %s" % _build_link(b) for b in self._failed_builds])
        return "\n".join(lines)


@attr.s
class ReasonConcurrentFailures(TreeClosureReason):
    _failed_builds_by_builder = attr.ib(type={str: build_pb2.Build})

    def bug_title(self):
        return "%d builders are failing" % len(self._failed_builds_by_builder)

    def bug_description(self):
        lines = [
            (
                "The tree was closed because %d builders are failing."
                % len(self._failed_builds_by_builder)
            ),
            "",
            "Failing builders:",
            "",
        ]
        for builder, latest_build in self._failed_builds_by_builder.items():
            lines.append("- %s: %s" % (builder, _build_link(latest_build)))
        return "\n".join(lines)


def _build_link(build):
    return "https://ci.chromium.org/b/%d" % build.id


def _get_tree_closure_reason(api, console, concurrent_failures, consecutive_failures):
    """Determines if and why the tree should be closed.

    Returns:
        A TreeClosureReason if the tree should be closed, otherwise None.
    """
    failing_builders = collections.OrderedDict()

    # TODO(olivernewman): Combine the search requests into a single batch RPC
    # request rather than doing them serially. This will likely be
    # significantly more efficient.
    for builder in console.builders:
        builds = _last_n_builds(api, builder, consecutive_failures)
        if len(builds) < consecutive_failures:
            # This builder doesn't yet have enough history to determine whether
            # it should be closed.
            continue
        builder_name = builder.name.split("/")[-1]
        if all(build.status != common_pb2.SUCCESS for build in builds):
            return ReasonConsecutiveFailures(
                builder=builder_name, failed_builds=builds,
            )

        latest_build = max(builds, key=lambda b: b.start_time.seconds)
        if latest_build.status != common_pb2.SUCCESS:
            failing_builders[builder_name] = latest_build

    if len(failing_builders) >= concurrent_failures:
        return ReasonConcurrentFailures(failing_builders)

    return None


def _last_n_builds(api, console_builder, n):
    # builder.name is of the form
    # "buildbucket/luci.{project}.{bucket}/{builder}".
    _, full_bucket, builder_name = console_builder.name.split("/")
    _, project, bucket = full_bucket.split(".", 2)
    predicate = builds_service_pb2.BuildPredicate(
        builder=builder_pb2.BuilderID(
            builder=builder_name, bucket=bucket, project=project,
        ),
        status=common_pb2.ENDED_MASK,  # Include only completed builds.
    )
    builds = api.buildbucket.search(predicate, limit=n, step_name=builder_name)
    return builds


def _file_bug(api, monorail_path, closure_reason, bug_components):
    """Every tree closure needs a tracking bug linked from the tree status."""
    args = [
        monorail_path,
        "new-issue",
        "-summary",
        closure_reason.bug_title(),
        "-description",
        closure_reason.bug_description(),
    ]
    for component in bug_components:
        args.extend(["-component", component])
    step = api.step(
        "create monorail bug",
        args,
        stdout=api.json.output(),
        step_test_data=lambda: api.json.test_api.output_stream({"id": 605}),
    )
    bug_id = step.stdout["id"]
    bug_link = "http://fxb/%d" % bug_id
    step.presentation.links["monorail link"] = bug_link
    return bug_link


def _close_tree(api, tree_hostname, password, message):
    api.python(
        "close tree",
        api.resource("tree_status.py"),
        [
            tree_hostname,
            "set",
            message,
            "--username",
            api.buildbucket.builder_name,
            "--password",
            password,
        ],
    )


def _can_close_tree(api, tree_hostname, grace_period):
    step = api.python(
        "get current tree status",
        api.resource("tree_status.py"),
        [tree_hostname, "get"],
        stdout=api.json.output(),
        step_test_data=lambda: api.json.test_api.output_stream({}),
    )
    status = step.stdout
    step.presentation.step_text = status["general_state"]
    step.presentation.links[tree_hostname] = "https://%s" % tree_hostname
    # No need to close the tree if it's already closed.
    if status["general_state"] != "open":
        return False
    open_date = datetime.datetime.strptime(status["date"], TREE_STATUS_DATE_FORMAT)
    open_duration = api.time.utcnow() - open_date
    return open_duration > grace_period


def GenTests(api):
    def pseudo_random_build_id(builder_string):
        return int(int(hashlib.sha256(builder_string).hexdigest(), 16) % 1e8)

    def test(
        name,
        builder_history=None,
        should_check_console=True,
        should_close_tree=False,
        concurrent_failures=2,
        consecutive_failures=2,
        tree_status="open",
        tree_status_age=DEFAULT_GRACE_PERIOD + datetime.timedelta(minutes=1),
    ):
        """Create a test case for running this recipe.

        Args:
            name (str): Name of the test case.
            builder_history (dict): Mapping from builder base name to a list
                of build status strings like "SUCCESS", corresponding to the
                builder's most recent builds in reverse chronological order
                (latest builds first).
            should_check_console (bool): Whether the recipe is expected to
                query luci-config and Buildbucket for builders and build results.
            should_close_tree (bool): Whether the recipe is expected to close
                the tree. Ignored if should_check_console is False.
            concurrent_failures (int): Passed as a property to RunSteps.
            consecutive_failures (int): Passed as a property to RunSteps.
            tree_status (str): Mock current status for the tree.
            tree_status_age (str): Mocked duration since the last tree status
                update.
        """
        if not builder_history:
            builder_history = {}

        project = "fuchsia"
        bucket = "global.ci"
        console_name = "global_ci"

        res = (
            api.status_check.test(
                name, status="failure" if should_close_tree else "success"
            )
            + api.buildbucket.try_build(project=project)
            + api.properties(
                console_name=console_name,
                concurrent_failures=concurrent_failures,
                consecutive_failures=consecutive_failures,
                tree_status_host="example.com",
                tree_status_password="pa$$word",
                monorail_cipd_package="fuchsia/infra/monorail/${platform}",
                bug_components=["tree-closure"],
            )
        )

        now = 1592654400
        res += api.time.seed(now)

        status_date = datetime.datetime.utcfromtimestamp(now) - tree_status_age
        res += api.step_data(
            "get current tree status",
            stdout=api.json.output(
                {
                    "general_state": tree_status,
                    "key": 12345,
                    "date": status_date.strftime(TREE_STATUS_DATE_FORMAT),
                }
            ),
        )

        checker = post_process.MustRun if should_close_tree else post_process.DoesNotRun
        res += api.post_process(checker, "create monorail bug")
        res += api.post_process(checker, "close tree")

        if should_check_console:
            res += api.post_process(post_process.MustRun, "check console health")
        else:
            res += api.post_process(post_process.DoesNotRun, "check console health")
            return res

        console_builders = []
        for builder in builder_history:
            console_builders.append(
                milo_pb2.Builder(
                    name="buildbucket/luci.%s.%s/%s" % (project, bucket, builder)
                )
            )

        milo_cfg = milo_pb2.Project(
            consoles=[
                milo_pb2.Console(
                    id=console_name,
                    name="global integration ci",
                    repo_url="https://fuchsia.googlesource.com/integration",
                    refs=["regexp:refs/heads/master"],
                    builders=console_builders,
                )
            ]
        )
        res += api.luci_config.mock_config("luci-milo.cfg", milo_cfg)

        # History is a list of builder statuses, most recent first.
        for builder, history in builder_history.items():
            search_results = []
            for i, status in enumerate(history):
                build = api.buildbucket.ci_build_message(
                    builder=builder,
                    bucket=bucket,
                    project=project,
                    build_id=pseudo_random_build_id(builder + str(i)),
                    status=status,
                )
                build.start_time.seconds = int(
                    now - datetime.timedelta(days=i).total_seconds()
                )
                search_results.append(build)
            res += api.buildbucket.simulated_search_results(
                search_results, step_name="check console health.%s" % builder,
            )

        return res

    # As long as the most recent build for each builder is green, we shouldn't
    # close the tree.
    yield test(
        name="all_green",
        builder_history=collections.OrderedDict(
            [
                ("core.arm64-asan", ["SUCCESS", "FAILURE"]),
                ("core.x64-asan", ["SUCCESS", "FAILURE"]),
            ],
        ),
    )

    # If any builder's most recent `consecutive_failures` builds have all failed,
    # close the tree.
    yield test(
        name="consecutive_failures",
        builder_history=collections.OrderedDict(
            [
                ("core.arm64-asan", ["SUCCESS", "SUCCESS"]),
                ("core.x64-asan", ["FAILURE", "FAILURE"]),
            ],
        ),
        should_close_tree=True,
    )

    # If `concurrent_failures` or more builders' most recent builds have all
    # failed, close the tree.
    yield test(
        name="concurrent_failures",
        builder_history=collections.OrderedDict(
            [
                ("core.arm64-asan", ["FAILURE", "SUCCESS"]),
                ("core.x64-asan", ["FAILURE", "SUCCESS"]),
            ],
        ),
        should_close_tree=True,
    )

    # The tree status shouldn't be changed if it was only recently opened.
    yield test(
        name="tree_recently_opened",
        tree_status_age=DEFAULT_GRACE_PERIOD - datetime.timedelta(minutes=1),
        should_check_console=False,
    )

    # The build should exit early if the tree is already closed.
    yield test(
        name="tree_already_closed", tree_status="closed", should_check_console=False
    )

    # Builders with no builds shouldn't affect the tree status.
    yield test(
        name="no_history",
        builder_history={"core.arm64-asan": []},
        should_close_tree=False,
    )

    # Builders with fewer than consecutive_failures builds shouldn't affect the
    # tree status.
    yield test(
        name="not_enough_history",
        builder_history={"core.arm64-asan": ["FAILURE"]},
        should_close_tree=False,
    )
