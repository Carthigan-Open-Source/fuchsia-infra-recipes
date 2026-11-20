# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.


from __future__ import annotations

import datetime
import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from google.protobuf import json_format, struct_pb2, timestamp_pb2

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.go.chromium.org.luci.cv.api.v0 import (
    run as run_pb,
    service_runs as service_runs_pb,
)
from PB.recipe_modules.fuchsia.gerrit_dependency_satisfy import options as gds_options
from PB.recipe_modules.fuchsia.gerrit_dependency_satisfy.tests.full import (
    InputProperties,
)

from RECIPE_MODULES.fuchsia import (
    gerrit_auto_submit as gerrit_auto_submit_module,
    gerrit_dependency_satisfy as gerrit_dependency_satisfy_module,
    tree_status as tree_status_module,
)
from RECIPE_MODULES.fuchsia.gerrit_dependency_satisfy.api import (
    BAD_DEPENDS_ON_MAYBE_TRANSIENT_TAG,
    BAD_DEPENDS_ON_TAG,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    json as json_module,
    luci_config as luci_config_module,
    properties as properties_module,
    proto as proto_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gerrit_dependency_satisfy: gerrit_dependency_satisfy_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    gerrit_auto_submit: gerrit_auto_submit_module.TEST_API
    json: json_module.TEST_API
    luci_config: luci_config_module.TEST_API
    properties: properties_module.TEST_API
    proto: proto_module.TEST_API
    tree_status: tree_status_module.TEST_API


INLINE_PROPERTIES_PROTO = """
import "recipe_modules/fuchsia/gerrit_dependency_satisfy/options.proto";

message InputProperties {
  recipe_modules.fuchsia.gerrit_dependency_satisfy.Options gerrit_dependency_satisfy_options = 1;

  bool dry_run = 2;
}
"""

PROPERTIES = InputProperties

# An hour before the clock the tests seed, so tryjobs are reusable by default.
TEST_NOW = datetime.datetime(2012, 5, 14, 12, 53, 20)
DEFAULT_TRYJOB_CREATE_TIME = TEST_NOW - datetime.timedelta(hours=1)


def RunSteps(api: DEPS, props: InputProperties) -> None:
    api.gerrit_dependency_satisfy(
        opts=props.gerrit_dependency_satisfy_options,
        dry_run=props.dry_run,
    )


def set_review_for_change(
    check: Any, steps: dict[str, Any], step_name: str, change_id: str
) -> None:
    """Checks that a `gerrit set-review` step targets the given change."""
    cmd = steps[step_name].cmd
    input_json = json.loads(cmd[cmd.index("-input") + 1])
    check(input_json["change_id"] == change_id)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def options(**kwargs: Any) -> recipe_test_api.TestData:
        return api.properties(
            InputProperties(
                gerrit_dependency_satisfy_options=gds_options.Options(
                    gerrit_hosts=[
                        "fuchsia-review.googlesource.com",
                        "other-review.googlesource.com",
                    ],
                    **kwargs,
                )
            )
        )

    def host_configs_options(
        other_auto_submit_label: str = "Other-Auto-Submit", **kwargs: Any
    ) -> recipe_test_api.TestData:
        return api.properties(
            InputProperties(
                gerrit_dependency_satisfy_options=gds_options.Options(
                    gerrit_host_configs=[
                        gds_options.Options.GerritHostConfig(
                            name="fuchsia-review.googlesource.com",
                            auto_submit_label="Fuchsia-Auto-Submit",
                        ),
                        gds_options.Options.GerritHostConfig(
                            name="other-review.googlesource.com",
                            auto_submit_label=other_auto_submit_label,
                        ),
                    ],
                    **kwargs,
                )
            )
        )

    def get_step_prefix(gerrit_host: str | None, iteration: int | None = None) -> str:
        if iteration is not None:
            return f"{iteration}.{gerrit_host}"
        return gerrit_host

    def fetch_cv_run_test_data(
        gerrit_host: str,
        change_id: str,
        parent_change_id: str,
        patchset: int = 2,
        previous_run_patchset: int | None = None,
        previous_run_outdated: bool = False,
        cv_runs_succeed: bool = True,
        has_runs: bool = True,
        dep_host: str = "fuchsia",
        tryjob_create_time: datetime.datetime = DEFAULT_TRYJOB_CREATE_TIME,
        tryjob_lookup_error: bool = False,
        tryjob_disable_reuse: bool = False,
        extra_leading_runs: Iterable[run_pb.Run] = (),
        cv_project: str = "turquoise",
        create_time: datetime.datetime | None = None,
        expect_tryjob_lookup: bool = True,
    ) -> recipe_test_api.TestData:
        tryjob_invocations = [
            api.gerrit_auto_submit.tryjob_invocation(disable_reuse=tryjob_disable_reuse)
        ]
        if has_runs:
            runs = list(extra_leading_runs) + [
                run_pb.Run(
                    id="projects/prj/runs/3",
                    cls=[run_pb.GerritChange(patchset=patchset)],
                    status=(
                        run_pb.Run.SUCCEEDED if cv_runs_succeed else run_pb.Run.FAILED
                    ),
                    start_time=timestamp_pb2.Timestamp(
                        seconds=4063228217
                    ),  # 2099-05-25 02:30:17+00:00
                    tryjob_invocations=tryjob_invocations,
                )
            ]
            if create_time:
                runs[-1].create_time.FromDatetime(create_time)
            if previous_run_patchset:
                runs.append(
                    run_pb.Run(
                        id="projects/prj/runs/4",
                        cls=[run_pb.GerritChange(patchset=previous_run_patchset)],
                        status=(
                            run_pb.Run.SUCCEEDED
                            if cv_runs_succeed
                            else run_pb.Run.FAILED
                        ),
                        start_time=timestamp_pb2.Timestamp(
                            seconds=0 if previous_run_outdated else 4063228217
                        ),
                        tryjob_invocations=tryjob_invocations,
                    )
                )
        else:
            runs = []
        prefix = f"{gerrit_host}.change {parent_change_id}"
        data = api.step_data(
            f"{prefix}.fetch {cv_project} CV status for {dep_host}-review.googlesource.com/{change_id}.request page 1",
            stdout=api.proto.output(service_runs_pb.SearchRunsResponse(runs=runs)),
        )
        # The tryjobs are only looked up for a passing run on the latest
        # patchset when tryjob reuse is allowed.
        if (
            expect_tryjob_lookup
            and has_runs
            and cv_runs_succeed
            and patchset == 2
            and not tryjob_disable_reuse
        ):
            step_name = f"{prefix}.get tryjobs for {change_id}"
            if tryjob_lookup_error:
                data += api.step_data(
                    step_name,
                    api.json.output_stream(
                        {"responses": [{"error": {"code": 5, "message": "not found"}}]},
                        retcode=1,
                    ),
                )
            else:
                data += api.buildbucket.simulated_get_multi(
                    [
                        api.gerrit_auto_submit.buildbucket_build(
                            create_time=tryjob_create_time
                        )
                    ],
                    step_name=step_name,
                )
        return data

    def set_cq_plus_one(
        gerrit_host: str,
        parent_change_id: str,
        set_cq_plus_one: bool = True,
        iteration: int = 0,
    ) -> recipe_test_api.TestData:
        suffix = f" ({iteration})" if iteration else ""
        must_run = post_process.MustRun if set_cq_plus_one else post_process.DoesNotRun
        return api.post_process(
            must_run, f"{gerrit_host}.change {parent_change_id}.set CQ +1{suffix}"
        )

    def change_query_test_data(
        gerrit_host: str,
        depends_on: Iterable[str] = (),
        iteration: int | None = None,
        auto_submit: bool = False,
        auto_submit_label: str = "Fuchsia-Auto-Submit",
        tag: str = "",
        missing_revision: bool = False,
        empty_revisions: bool = False,
        extra_change_ids: Iterable[str] = (),
        project: str = "myProject",
        depends_on_v2: bool = False,
    ) -> recipe_test_api.TestData:
        message = "\n".join(
            [
                "Implementing Feature X",
                "",
                "Bug: 123456",
                "Change-Id: I8473b95934b5732ac55d26311a706c9c2bde9939",
            ]
            + [f"Depends-on: {d}" for d in depends_on]
            + (["Depends-on-v2: true"] if depends_on_v2 else [])
        )

        labels = (
            {
                auto_submit_label: {
                    "approved": {
                        "_account_id": 3873,
                    },
                }
            }
            if auto_submit
            else {auto_submit_label: {}}
        )

        current_revision = (
            "" if missing_revision else "27cc4558b5a3d3387dd11ee2df7a117e7e581822"
        )
        revisions = (
            {}
            if (missing_revision or empty_revisions)
            else {
                current_revision: {
                    "commit": {"message": message},
                }
            }
        )

        return api.step_data(
            f"{get_step_prefix(gerrit_host, iteration)}.get changes",
            api.json.output(
                [
                    {
                        "id": "myProject~3965",
                        "change_id": "I8473b95934b5732ac55d26311a706c9c2bde9939",
                        "owner": {
                            "_account_id": 3873,
                        },
                        "branch": "main",
                        "project": project,
                        "_number": 3965,
                        "current_revision": current_revision,
                        "revisions": revisions,
                        "labels": labels,
                        "submit_requirements": [
                            {
                                "status": "UNSATISFIED",
                                "name": "Dependencies-Satisfied",
                            },
                        ],
                        "current_revision_number": 2,
                        "messages": [
                            {
                                "_revision_number": 1,
                            },
                            {
                                "tag": tag,
                                "_revision_number": 2,
                            },
                        ],
                    }
                ]
                + [
                    {
                        "id": f"myProject~{cid}",
                        "change_id": cid,
                        "branch": "main",
                        "project": "myProject",
                    }
                    for cid in extra_change_ids
                ]
            ),
        )

    def changes_submitted_together_test_data(
        parent_change_id: str,
        other_change_count: int = 0,
        gerrit_host: str | None = None,
        iteration: int | None = None,
    ) -> recipe_test_api.TestData:
        return api.step_data(
            f"{get_step_prefix(gerrit_host, iteration)}.change {parent_change_id}.fetch unsubmitted parent changes",
            api.json.output(
                {
                    "changes": [
                        {
                            "id": "myProject~main~I8473b95934b5732ac55d26311a706c9c2bde994%d"
                            % n,
                        }
                        for n in range(other_change_count)
                    ],
                    "non_visible_changes": other_change_count,
                }
            ),
        )

    def mergeable_test_data(
        change_id: str,
        mergeable: bool,
        gerrit_host: str | None = None,
        iteration: int | None = None,
    ) -> recipe_test_api.TestData:
        return api.override_step_data(
            f"{get_step_prefix(gerrit_host, iteration)}.change {change_id}.get mergeable",
            api.json.output({"mergeable": mergeable}),
        )

    def get_dependency_status_test_data(
        gerrit_host: str,
        change_id: str,
        parent_change_id: str,
        dep_host: str | None = None,
        submitted: bool = True,
        iteration: int | None = None,
        auto_submit: bool = True,
        auto_submit_label: str = "Fuchsia-Auto-Submit",
        depends_on: Iterable[str] = (),
        work_in_progress: bool = False,
        submit_requirements_satisfied: bool = True,
        num_changes: int = 1,
        returned_change_id: str | None = None,
        missing_revision: bool = False,
        project: str = "myProject",
        roll_changes: Iterable[str] | None = None,
        old_roll_tag: bool = False,
        status: str | None = None,
    ) -> recipe_test_api.TestData:
        dep_host = dep_host or gerrit_host
        actual_change_id = returned_change_id or change_id

        message = "\n".join(
            [
                "Implementing Feature X",
                "",
                "Bug: 123456",
                f"Change-Id: {actual_change_id}",
            ]
            + [f"Depends-on: {d}" for d in depends_on]
        )

        labels = (
            {
                auto_submit_label: {
                    "approved": {
                        "_account_id": 3873,
                    },
                }
            }
            if auto_submit
            else {auto_submit_label: {}}
        )

        current_revision = (
            "" if missing_revision else "27cc4558b5a3d3387dd11ee2df7a117e7e581822"
        )
        revisions = (
            {}
            if missing_revision
            else {
                current_revision: {
                    "commit": {"message": message},
                }
            }
        )

        wip_kwargs = {}
        if work_in_progress:
            # `work_in_progress` is only set if True.
            wip_kwargs["work_in_progress"] = True

        messages = [
            {"_revision_number": 1},
            {"_revision_number": 2},
        ]
        if old_roll_tag:
            messages.append(
                {"tag": "autogenerated:turquoise:roll-commenter:bbid=12345"}
            )
        if roll_changes:
            for rc in roll_changes:
                messages.append({"tag": f"autogenerated:roll-complete:{rc}"})

        changes = [
            {
                "id": actual_change_id,
                "change_id": actual_change_id,
                "project": project,
                "_number": 13532,
                "branch": "main",
                "status": status or ("MERGED" if submitted else "NEW"),
                "owner": {
                    "_account_id": 3873,
                },
                "current_revision": current_revision,
                "revisions": revisions,
                "current_revision_number": 2,
                "messages": messages,
                "submit_requirements": [
                    {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                    {
                        "status": (
                            "SATISFIED"
                            if submit_requirements_satisfied
                            else "UNSATISFIED"
                        ),
                        "name": "API-Review",
                    },
                ],
                "labels": labels,
                **wip_kwargs,
            }
        ] * num_changes

        return api.step_data(
            (
                f"{get_step_prefix(gerrit_host, iteration)}."
                f"change {parent_change_id}."
                f"get dependency status for {dep_host}:{change_id}"
            ),
            api.json.output(changes),
        )

    def get_roll_change_details_test_data(
        gerrit_host: str,
        parent_change_id: str,
        roll_host: str,
        change_num: int | str,
        project: str,
        iteration: int | None = None,
        roll_change: str | None = None,
    ) -> recipe_test_api.TestData:
        messages = [{"_revision_number": 1}]
        if roll_change:
            messages.append({"tag": f"autogenerated:roll-complete:{roll_change}"})
        return api.step_data(
            (
                f"{get_step_prefix(gerrit_host, iteration)}."
                f"change {parent_change_id}."
                f"get change details for https://{roll_host}/{change_num}"
            ),
            api.json.output(
                {
                    # Roll CLs may be looked up by "project~branch~Change-Id"
                    # rather than by change number.
                    **(
                        {"_number": int(change_num)}
                        if str(change_num).isdigit()
                        else {}
                    ),
                    "project": project,
                    "messages": messages,
                }
            ),
        )

    def get_roll_build_test_data(
        gerrit_host: str,
        parent_change_id: str,
        build_id: int,
        gerrit_changes: Iterable[dict[str, Any]],
    ) -> recipe_test_api.TestData:
        return api.buildbucket.simulated_get(
            build_pb2.Build(
                id=build_id,
                output=build_pb2.Build.Output(
                    properties=json_format.ParseDict(
                        {"gerrit_changes": list(gerrit_changes)},
                        struct_pb2.Struct(),
                    )
                ),
            ),
            step_name=(
                f"{gerrit_host}.change {parent_change_id}.get roll build b{build_id}"
            ),
        )

    def pigweed_rollers() -> list[gds_options.Options.Roller]:
        return [
            gds_options.Options.Roller(
                source_repo="https://fuchsia.googlesource.com/myProject",
                dest_repo="https://pigweed.googlesource.com/pigweed/kudzu",
            ),
            gds_options.Options.Roller(
                source_repo="https://other.googlesource.com/myProject",
                dest_repo="https://pigweed.googlesource.com/pigweed/kudzu",
            ),
        ]

    def default_rollers() -> list[gds_options.Options.Roller]:
        return [
            gds_options.Options.Roller(
                source_repo="https://other.googlesource.com/myProject",
                dest_repo="https://fuchsia.googlesource.com/integration",
            ),
            gds_options.Options.Roller(
                source_repo="https://fuchsia.googlesource.com/myProject",
                dest_repo="https://fuchsia.googlesource.com/integration",
            ),
        ]

    def set_satisfied(
        gerrit_host: str, parent_change_id: str, iteration: int | None = None
    ) -> recipe_test_api.TestData:
        return api.step_data(
            f"{get_step_prefix(gerrit_host, iteration)}.change {parent_change_id}.set Dependencies-Satisfied +1",
        )

    def submit_change(
        gerrit_host: str, parent_change_id: str, iteration: int | None = None
    ) -> recipe_test_api.TestData:
        return api.step_data(
            f"{get_step_prefix(gerrit_host, iteration)}.change {parent_change_id}.submit change",
        )

    def send_comments(
        gerrit_host: str, parent_change_id: str, iteration: int | None = None
    ) -> recipe_test_api.TestData:
        return api.step_data(
            f"{get_step_prefix(gerrit_host, iteration)}.change {parent_change_id}.send comments",
        )

    def send_no_auto_submit_comments(
        gerrit_host: str, parent_change_id: str, iteration: int | None = None
    ) -> recipe_test_api.TestData:
        return api.step_data(
            f"{get_step_prefix(gerrit_host, iteration)}.change {parent_change_id}.send no auto-submit comments",
        )

    yield (
        api.test("dry_run_multiple")
        + options()
        + api.properties(InputProperties(dry_run=True))
        + change_query_test_data("fuchsia", depends_on=["Iabcdef", "I67890"])
        + get_dependency_status_test_data(
            "fuchsia",
            "Iabcdef",
            "myProject~3965",
            dep_host="fuchsia",
            submitted=False,
        )
        + get_dependency_status_test_data(
            "fuchsia", "I67890", "myProject~3965", dep_host="fuchsia"
        )
        + change_query_test_data("other", depends_on=["I12345", "fuchsia:I67890"])
        + get_dependency_status_test_data(
            "other", "I12345", "myProject~3965", dep_host="other"
        )
    )

    yield (
        api.test("test_submission")
        + options()
        + change_query_test_data("other", depends_on=["Iabcdef", "fuchsia: I12345"])
        + get_dependency_status_test_data(
            "other", "Iabcdef", "myProject~3965", dep_host="other"
        )
        + get_dependency_status_test_data(
            "other", "I12345", "myProject~3965", dep_host="fuchsia"
        )
        + set_satisfied("other", "myProject~3965")
    )

    yield (
        api.test("test_submission_change_id_not_found")
        + options()
        + change_query_test_data(
            "other",
            depends_on=["Iabcdef", "fuchsia:I12345"],
        )
        + get_dependency_status_test_data(
            "other",
            "Iabcdef",
            "myProject~3965",
            num_changes=0,
        )
        + send_comments("other", "myProject~3965")
    )

    yield (
        api.test("test_submission_change_id_dupes")
        + options()
        + change_query_test_data(
            "other",
            depends_on=["Iabcdef", "fuchsia:I12345"],
        )
        + get_dependency_status_test_data(
            "other",
            "Iabcdef",
            "myProject~3965",
            # Multiple changes with the same change ID.
            num_changes=2,
        )
        + send_comments("other", "myProject~3965")
    )

    yield (
        api.test("already_commented")
        + options()
        + change_query_test_data("other", tag=BAD_DEPENDS_ON_TAG)
    )

    yield (
        api.test("repeat_duration")
        + options(repeat_duration_seconds=3)
        + change_query_test_data(
            "other",
            depends_on=["Iabcdef", "fuchsia:I12345"],
            iteration=0,
        )
        + get_dependency_status_test_data(
            "other", "I12345", "myProject~3965", dep_host="fuchsia", iteration=0
        )
        + get_dependency_status_test_data(
            "other", "Iabcdef", "myProject~3965", dep_host="other", iteration=0
        )
        + set_satisfied("other", "myProject~3965", iteration=0)
    )

    yield (
        api.test("malformed_depends_on_footer")
        + options()
        + change_query_test_data(
            "other",
            depends_on=[
                "123",  # Integer IDs are not accepted.
                "fuchsia:I12345",
            ],
        )
        + send_comments("other", "myProject~3965")
    )

    # A Change-Id with characters that would break the Gerrit query is
    # rejected before querying.
    yield (
        api.test("depends_on_footer_query_syntax")
        + options()
        + change_query_test_data("other", depends_on=["I12345)"])
        + send_comments("other", "myProject~3965")
        + api.post_process(
            post_process.StepTextContains,
            "other.change myProject~3965",
            ["is not a valid Depends-on format"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("depends_on_footer_disallowed_host")
        + options()
        + change_query_test_data(
            "other",
            depends_on=["disallowed-host:I12345"],
        )
        + send_comments("other", "myProject~3965")
    )

    yield (
        api.test("test_atomic_changes_processing_one_change_not_auto_submit")
        + options()
        + change_query_test_data("other", depends_on=["fuchsia: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
    )

    yield (
        api.test("test_atomic_changes_processing_no_success_cv")
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data("other", "13532", "myProject~3965", patchset=1)
        + fetch_cv_run_test_data(
            "other",
            "3965",
            "myProject~3965",
            cv_runs_succeed=False,
            previous_run_patchset=1,
            dep_host="other",
        )
        + set_cq_plus_one("other", "myProject~3965")
        + set_cq_plus_one("other", "myProject~3965", iteration=2)
    )

    yield (
        api.test("test_atomic_changes_processing_outdated_cv")
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data("other", "13532", "myProject~3965")
        + fetch_cv_run_test_data(
            "other",
            "3965",
            "myProject~3965",
            cv_runs_succeed=False,
            previous_run_patchset=2,
            previous_run_outdated=True,
            dep_host="other",
        )
        + set_cq_plus_one("other", "myProject~3965")
        + set_cq_plus_one("other", "myProject~3965", iteration=2, set_cq_plus_one=False)
    )

    yield (
        api.test("test_atomic_changes_retry_cv_only_once")
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data(
            "other",
            "13532",
            "myProject~3965",
        )
        + fetch_cv_run_test_data(
            "other",
            "3965",
            "myProject~3965",
            cv_runs_succeed=False,
            previous_run_patchset=2,
            dep_host="other",
        )
        + set_cq_plus_one("other", "myProject~3965", set_cq_plus_one=False)
    )

    yield (
        api.test("test_atomic_changes_processing_no_cv_executed")
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data("other", "13532", "myProject~3965", has_runs=False)
        + fetch_cv_run_test_data(
            "other", "3965", "myProject~3965", dep_host="other", has_runs=False
        )
    )

    yield (
        api.test("test_atomic_changes_processing_sub_requirements_not_satisfied")
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
            submit_requirements_satisfied=False,
        )
    )

    yield (
        api.test("test_atomic_changes_processing_wip")
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
            work_in_progress=True,
        )
    )

    yield (
        api.test("test_atomic_changes_processing_with_unsubmitted_parent_changes")
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + changes_submitted_together_test_data(
            "myProject~3965", gerrit_host="other", other_change_count=1
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
    )

    yield (
        api.test("test_atomic_changes_processing_with_merge_conflict")
        + api.properties(InputProperties(dry_run=True))
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + mergeable_test_data("myProject~3965", mergeable=False, gerrit_host="other")
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
    )

    # Mergeability can change without the change's revision changing, e.g.
    # when a conflicting change lands or is reverted. Make sure an earlier
    # result isn't reused.
    yield (
        api.test("test_atomic_changes_merge_conflict_after_mergeable")
        + api.properties(InputProperties(dry_run=True))
        + options(repeat_duration_seconds=3)
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True, iteration=0
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
            iteration=0,
        )
        # No CV runs yet, so the group isn't approved in the first iteration.
        + fetch_cv_run_test_data("0.other", "13532", "myProject~3965", has_runs=False)
        + fetch_cv_run_test_data(
            "0.other", "3965", "myProject~3965", dep_host="other", has_runs=False
        )
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True, iteration=1
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
            iteration=1,
        )
        + mergeable_test_data(
            "myProject~3965", mergeable=False, gerrit_host="other", iteration=1
        )
        + api.post_process(
            post_process.DoesNotRun,
            "0.other.change myProject~3965.send merge conflict comment",
        )
        + api.post_process(
            post_process.MustRun,
            "1.other.change myProject~3965.send merge conflict comment",
        )
    )

    yield (
        api.test("test_atomic_changes_mergeable_after_merge_conflict")
        + api.properties(InputProperties(dry_run=True))
        + options(repeat_duration_seconds=3)
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True, iteration=0
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
            iteration=0,
        )
        + mergeable_test_data(
            "myProject~3965", mergeable=False, gerrit_host="other", iteration=0
        )
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True, iteration=1
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
            iteration=1,
        )
        + fetch_cv_run_test_data("1.other", "13532", "myProject~3965", has_runs=False)
        + fetch_cv_run_test_data(
            "1.other", "3965", "myProject~3965", dep_host="other", has_runs=False
        )
        + api.post_process(
            post_process.MustRun,
            "0.other.change myProject~3965.send merge conflict comment",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "1.other.change myProject~3965.send merge conflict comment",
        )
    )

    yield (
        api.test("test_atomic_changes_processing")
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + options(
            atomic_commit_repo_groups=[
                gds_options.Options.AtomicCommitRepoGroup(
                    remotes=[
                        "https://fuchsia.googlesource.com/myProject",
                        "https://other.googlesource.com/myProject",
                    ]
                )
            ]
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data("other", "13532", "myProject~3965")
        + fetch_cv_run_test_data("other", "3965", "myProject~3965", dep_host="other")
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.submit change",
        )
    )

    yield (
        api.test("test_atomic_changes_processing_v2")
        + options(
            atomic_commit_repo_groups=[
                gds_options.Options.AtomicCommitRepoGroup(
                    remotes=[
                        "https://fuchsia.googlesource.com/myProject",
                        "https://other.googlesource.com/myProject",
                    ]
                )
            ]
        )
        + change_query_test_data(
            "other",
            depends_on=["fuchsia: I12345"],
            auto_submit=True,
            depends_on_v2=True,
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data("other", "13532", "myProject~3965")
        + fetch_cv_run_test_data("other", "3965", "myProject~3965", dep_host="other")
        + api.luci_config.mock_config(
            project="turquoise",
            config_name="commit-queue.cfg",
            data="""
config_groups {
  name: "project"
  verifiers {
    tree_status {
      tree_name: "tree"
    }
  }
}
""",
            nesting="other.change myProject~3965",
        )
        + set_satisfied("other", "myProject~3965")
        + submit_change("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.get current tree status",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.get current tree status (2)",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.submit change",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.submit change (2)",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_atomic_changes_partially_merged_recovery")
        + options(
            atomic_commit_repo_groups=[
                gds_options.Options.AtomicCommitRepoGroup(
                    remotes=[
                        "https://fuchsia.googlesource.com/myProject",
                        "https://other.googlesource.com/myProject",
                    ]
                )
            ]
        )
        + change_query_test_data(
            "other",
            depends_on=["fuchsia: I12345"],
            auto_submit=True,
            depends_on_v2=True,
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=True,
        )
        + fetch_cv_run_test_data("other", "3965", "myProject~3965", dep_host="other")
        + api.luci_config.mock_config(
            project="turquoise",
            config_name="commit-queue.cfg",
            data="""
config_groups {
  name: "project"
  verifiers {
    tree_status {
      tree_name: "tree"
    }
  }
}
""",
            nesting="other.change myProject~3965",
        )
        + set_satisfied("other", "myProject~3965")
        + submit_change("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.submit change",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.submit change (2)",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_atomic_changes_processing_dry_run")
        + options(
            atomic_commit_repo_groups=[
                gds_options.Options.AtomicCommitRepoGroup(
                    remotes=[
                        "https://fuchsia.googlesource.com/myProject",
                        "https://other.googlesource.com/myProject",
                    ]
                )
            ]
        )
        + api.properties(InputProperties(dry_run=True))
        + change_query_test_data(
            "other",
            depends_on=["fuchsia: I12345"],
            auto_submit=True,
            depends_on_v2=True,
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data("other", "13532", "myProject~3965")
        + fetch_cv_run_test_data("other", "3965", "myProject~3965", dep_host="other")
        + api.luci_config.mock_config(
            project="turquoise",
            config_name="commit-queue.cfg",
            data='config_groups { name: "project" }',
            nesting="other.change myProject~3965",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.dry run, skipping submit",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.submit change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_atomic_changes_processing_tree_closed")
        + options(
            atomic_commit_repo_groups=[
                gds_options.Options.AtomicCommitRepoGroup(
                    remotes=[
                        "https://fuchsia.googlesource.com/myProject",
                        "https://other.googlesource.com/myProject",
                    ]
                )
            ]
        )
        + change_query_test_data(
            "other",
            depends_on=["fuchsia: I12345"],
            auto_submit=True,
            depends_on_v2=True,
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data("other", "13532", "myProject~3965")
        + fetch_cv_run_test_data("other", "3965", "myProject~3965", dep_host="other")
        + api.luci_config.mock_config(
            project="turquoise",
            config_name="commit-queue.cfg",
            data="""
config_groups {
  name: "project"
  verifiers {
    tree_status {
      tree_name: "tree"
    }
  }
}
""",
            nesting="other.change myProject~3965",
        )
        + api.tree_status.get(
            state="CLOSED",
            tree_name="tree",
            prefix="other.change myProject~3965",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "other.change myProject~3965",
            "tree for myProject is closed",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.submit change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_atomic_changes_submit_failure_unsets_ds")
        + options(
            atomic_commit_repo_groups=[
                gds_options.Options.AtomicCommitRepoGroup(
                    remotes=[
                        "https://fuchsia.googlesource.com/myProject",
                        "https://other.googlesource.com/myProject",
                    ]
                )
            ]
        )
        + change_query_test_data(
            "other",
            depends_on=["fuchsia: I12345"],
            auto_submit=True,
            depends_on_v2=True,
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data("other", "13532", "myProject~3965")
        + fetch_cv_run_test_data("other", "3965", "myProject~3965", dep_host="other")
        + api.luci_config.mock_config(
            project="turquoise",
            config_name="commit-queue.cfg",
            data='config_groups { name: "project" }',
            nesting="other.change myProject~3965",
        )
        + set_satisfied("other", "myProject~3965")
        + api.step_data(
            "other.change myProject~3965.submit change",
            retcode=1,
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.unset Dependencies-Satisfied",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "other.change myProject~3965",
            "failed to submit fuchsia-review.googlesource.com/13532",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_atomic_changes_rebased_refreshes_details")
        + options(
            atomic_commit_repo_groups=[
                gds_options.Options.AtomicCommitRepoGroup(
                    remotes=[
                        "https://fuchsia.googlesource.com/myProject",
                        "https://other.googlesource.com/myProject",
                    ]
                )
            ]
        )
        + change_query_test_data(
            "other",
            depends_on=["fuchsia: I12345"],
            auto_submit=True,
            depends_on_v2=True,
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + mergeable_test_data("myProject~3965", mergeable=False, gerrit_host="other")
        + api.step_data(
            "other.change myProject~3965.rebase",
            api.json.output({"current_revision": "new_rev"}),
        )
        + api.step_data(
            "other.change myProject~3965.refresh rebased change details",
            api.json.output(
                {
                    "id": "I12345",
                    "change_id": "I12345",
                    "project": "myProject",
                    "_number": 13532,
                    "branch": "main",
                    "status": "NEW",
                    "owner": {"_account_id": 3873},
                    "current_revision": "new_rev",
                    "revisions": {
                        "new_rev": {
                            "commit": {"message": "Rebased"},
                        }
                    },
                    "current_revision_number": 3,
                    "messages": [],
                }
            ),
        )
        + fetch_cv_run_test_data(
            "other",
            "13532",
            "myProject~3965",
            patchset=2,
            expect_tryjob_lookup=False,
        )
        + fetch_cv_run_test_data("other", "3965", "myProject~3965", dep_host="other")
        + set_cq_plus_one("other", "myProject~3965", set_cq_plus_one=True)
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.refresh rebased change details",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_atomic_changes_no_matching_cq_config_group")
        + options(
            atomic_commit_repo_groups=[
                gds_options.Options.AtomicCommitRepoGroup(
                    remotes=[
                        "https://fuchsia.googlesource.com/myProject",
                        "https://other.googlesource.com/myProject",
                    ]
                )
            ]
        )
        + change_query_test_data(
            "other",
            depends_on=["fuchsia: I12345"],
            auto_submit=True,
            depends_on_v2=True,
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data("other", "13532", "myProject~3965")
        + fetch_cv_run_test_data("other", "3965", "myProject~3965", dep_host="other")
        + api.post_process(
            post_process.StepTextEquals,
            "other.change myProject~3965",
            "no CQ config group matched for fuchsia-review.googlesource.com/13532",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.submit change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Runs from all CV projects are merged, so the newer passing run in proj-b
    # takes precedence over the older failed run in proj-a.
    yield (
        api.test("test_atomic_changes_multiple_cv_projects")
        + options(cv_projects=["proj-a", "proj-b"])
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data(
            "other",
            "13532",
            "myProject~3965",
            cv_project="proj-a",
            cv_runs_succeed=False,
        )
        + fetch_cv_run_test_data(
            "other",
            "13532",
            "myProject~3965",
            cv_project="proj-b",
            create_time=DEFAULT_TRYJOB_CREATE_TIME,
        )
        + fetch_cv_run_test_data(
            "other",
            "3965",
            "myProject~3965",
            dep_host="other",
            cv_project="proj-a",
            cv_runs_succeed=False,
        )
        + fetch_cv_run_test_data(
            "other",
            "3965",
            "myProject~3965",
            dep_host="other",
            cv_project="proj-b",
            create_time=DEFAULT_TRYJOB_CREATE_TIME,
        )
        + set_cq_plus_one("other", "myProject~3965", set_cq_plus_one=False)
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    def atomic_tryjob_test(
        name: str, retriggers: bool = False, **cv_kwargs: Any
    ) -> recipe_test_api.TestData:
        return (
            api.test(name)
            + options()
            + change_query_test_data(
                "other", depends_on=["fuchsia: I12345"], auto_submit=True
            )
            + get_dependency_status_test_data(
                "other",
                "I12345",
                "myProject~3965",
                dep_host="fuchsia",
                depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
                submitted=False,
            )
            + fetch_cv_run_test_data("other", "13532", "myProject~3965", **cv_kwargs)
            + fetch_cv_run_test_data(
                "other", "3965", "myProject~3965", dep_host="other"
            )
            + api.post_process(
                post_process.DoesNotRun,
                "other.change myProject~3965.set Dependencies-Satisfied +1",
            )
            + set_cq_plus_one("other", "myProject~3965", set_cq_plus_one=retriggers)
        )

    # Too old to label, but CV would still reuse them, so wait for them to
    # expire rather than retriggering.
    yield atomic_tryjob_test(
        "test_atomic_changes_stale_tryjobs",
        tryjob_create_time=TEST_NOW - datetime.timedelta(hours=23, minutes=30),
    ) + api.post_process(
        post_process.StepTextEquals,
        "other.change myProject~3965",
        "Presubmit-Verified tryjobs too old to reuse "
        "for fuchsia-review.googlesource.com/13532",
    )

    # CV won't reuse these, so a new dry run gets fresh tryjobs.
    yield atomic_tryjob_test(
        "test_atomic_changes_expired_tryjobs_retrigger",
        retriggers=True,
        tryjob_create_time=TEST_NOW - datetime.timedelta(hours=25),
    ) + api.post_process(
        post_process.StepTextEquals,
        "other.change myProject~3965",
        "Presubmit-Verified tryjobs too old to reuse "
        "for fuchsia-review.googlesource.com/13532",
    )

    yield atomic_tryjob_test(
        "test_atomic_changes_undated_tryjobs", tryjob_create_time=None
    ) + api.post_process(
        post_process.StepTextEquals,
        "other.change myProject~3965",
        "could not date Presubmit-Verified tryjobs "
        "for fuchsia-review.googlesource.com/13532",
    )

    # A passing run with 0 critical tryjobs (e.g. a No-Try: true revert) has
    # no builds to expire, so atomic submission proceeds.
    no_critical_run = run_pb.Run(
        id="projects/prj/runs/3",
        cls=[run_pb.GerritChange(patchset=2)],
        status=run_pb.Run.SUCCEEDED,
        start_time=timestamp_pb2.Timestamp(seconds=4063228218),
        tryjob_invocations=[],
    )
    no_critical_run.create_time.FromDatetime(TEST_NOW - datetime.timedelta(minutes=5))
    yield (
        api.test("test_atomic_changes_no_critical_tryjobs")
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data(
            "other",
            "13532",
            "myProject~3965",
            extra_leading_runs=[no_critical_run],
            expect_tryjob_lookup=False,
        )
        + fetch_cv_run_test_data("other", "3965", "myProject~3965", dep_host="other")
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.get tryjobs for 13532",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield atomic_tryjob_test(
        "test_atomic_changes_tryjob_lookup_failure", tryjob_lookup_error=True
    ) + api.post_process(
        post_process.StepTextEquals,
        "other.change myProject~3965",
        "could not look up Presubmit-Verified tryjobs "
        "for fuchsia-review.googlesource.com/13532",
    )

    yield (
        atomic_tryjob_test(
            "test_atomic_changes_tryjob_reuse_disabled",
            tryjob_disable_reuse=True,
        )
        + api.post_process(
            post_process.StepTextEquals,
            "other.change myProject~3965",
            "passing CV run has tryjobs CV never reuses "
            "for fuchsia-review.googlesource.com/13532",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.send tryjob reuse disabled comment",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_atomic_changes_ignores_canceled_and_new_patchset_runs")
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data(
            "other",
            "13532",
            "myProject~3965",
            extra_leading_runs=[
                run_pb.Run(
                    id="projects/prj/runs/1",
                    cls=[run_pb.GerritChange(patchset=2)],
                    status=run_pb.Run.CANCELLED,
                    start_time=timestamp_pb2.Timestamp(seconds=4063228217),
                ),
                run_pb.Run(
                    id="projects/prj/runs/2",
                    cls=[run_pb.GerritChange(patchset=2)],
                    mode="NEW_PATCHSET_RUN",
                    status=run_pb.Run.SUCCEEDED,
                    start_time=timestamp_pb2.Timestamp(seconds=4063228217),
                ),
            ],
        )
        + fetch_cv_run_test_data("other", "3965", "myProject~3965", dep_host="other")
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1 (2)",
        )
        + set_cq_plus_one("other", "myProject~3965", set_cq_plus_one=False)
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_atomic_changes_retry_cv_after_new_patchset_and_failed_runs")
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data("other", "13532", "myProject~3965")
        + fetch_cv_run_test_data(
            "other",
            "3965",
            "myProject~3965",
            cv_runs_succeed=False,
            dep_host="other",
            extra_leading_runs=[
                run_pb.Run(
                    id="projects/prj/runs/2",
                    cls=[run_pb.GerritChange(patchset=2)],
                    mode="NEW_PATCHSET_RUN",
                    status=run_pb.Run.SUCCEEDED,
                    start_time=timestamp_pb2.Timestamp(seconds=4063228217),
                ),
            ],
        )
        + set_cq_plus_one("other", "myProject~3965", set_cq_plus_one=True)
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_atomic_changes_no_retry_after_canceled_and_failed_runs")
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data("other", "13532", "myProject~3965")
        + fetch_cv_run_test_data(
            "other",
            "3965",
            "myProject~3965",
            cv_runs_succeed=False,
            dep_host="other",
            extra_leading_runs=[
                run_pb.Run(
                    id="projects/prj/runs/1",
                    cls=[run_pb.GerritChange(patchset=2)],
                    status=run_pb.Run.CANCELLED,
                    start_time=timestamp_pb2.Timestamp(seconds=4063228217),
                ),
            ],
        )
        + set_cq_plus_one("other", "myProject~3965", set_cq_plus_one=False)
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_atomic_changes_only_canceled_runs_no_retrigger_after_retry")
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data("other", "13532", "myProject~3965")
        + api.step_data(
            "other.change myProject~3965.fetch turquoise CV status for other-review.googlesource.com/3965.request page 1",
            stdout=api.proto.output(
                service_runs_pb.SearchRunsResponse(
                    runs=[
                        run_pb.Run(
                            id="projects/prj/runs/1",
                            cls=[run_pb.GerritChange(patchset=2)],
                            status=run_pb.Run.CANCELLED,
                            create_time=timestamp_pb2.Timestamp(seconds=4063228217),
                        ),
                        run_pb.Run(
                            id="projects/prj/runs/2",
                            cls=[run_pb.GerritChange(patchset=2)],
                            status=run_pb.Run.CANCELLED,
                            start_time=timestamp_pb2.Timestamp(seconds=4063228200),
                        ),
                    ]
                )
            ),
        )
        + set_cq_plus_one("other", "myProject~3965", set_cq_plus_one=False)
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_atomic_changes_pending_cv_run")
        + options()
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + fetch_cv_run_test_data("other", "13532", "myProject~3965")
        + fetch_cv_run_test_data(
            "other",
            "3965",
            "myProject~3965",
            cv_runs_succeed=False,
            dep_host="other",
            # A PENDING run in CV has no start_time set yet.
            extra_leading_runs=[
                run_pb.Run(
                    id="projects/prj/runs/1",
                    cls=[run_pb.GerritChange(patchset=2)],
                    status=run_pb.Run.PENDING,
                ),
            ],
        )
        + set_cq_plus_one("other", "myProject~3965", set_cq_plus_one=False)
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_atomic_changes_processing_change_id_error_dryrun")
        + options()
        + api.properties(InputProperties(dry_run=True))
        + change_query_test_data(
            "other", depends_on=["fuchsia: 12345"], auto_submit=True
        )
    )

    yield (
        api.test("test_atomic_changes_not_supported_remote")
        + options(
            atomic_commit_repo_groups=[
                gds_options.Options.AtomicCommitRepoGroup(
                    remotes=[
                        "https://other.googlesource.com/fuchsia",
                        "https://other.googlesource.com/vendor/google",
                    ]
                )
            ]
        )
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
    )

    # The repo group would allow this circular dependency, but
    # disable_atomic_commits takes precedence.
    yield (
        api.test("test_atomic_changes_disabled")
        + options(
            disable_atomic_commits=True,
            atomic_commit_repo_groups=[
                gds_options.Options.AtomicCommitRepoGroup(
                    remotes=[
                        "https://fuchsia.googlesource.com/myProject",
                        "https://other.googlesource.com/myProject",
                    ]
                )
            ],
        )
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.send atomic commits disabled comment",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.send not supported remote comments",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("already_commented_missing_dependency")
        + options()
        + change_query_test_data(
            "other",
            depends_on=["Iabcdef"],
            tag=BAD_DEPENDS_ON_MAYBE_TRANSIENT_TAG,
        )
        + get_dependency_status_test_data(
            "other",
            "Iabcdef",
            "myProject~3965",
            num_changes=0,
        )
        + api.post_process(
            post_process.DoesNotRun, "other.change myProject~3965.send comments"
        )
    )

    yield (
        api.test("test_same_repo_circular_dependency")
        + options()
        + change_query_test_data(
            "other",
            depends_on=["Iabcdef"],
            auto_submit=True,
            extra_change_ids=["Iabcdef"],
        )
        + get_dependency_status_test_data(
            "other",
            "Iabcdef",
            "myProject~3965",
            dep_host="other",
            depends_on=["I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.send same repo circular dependency comment",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~Iabcdef",
        )
    )

    yield (
        api.test("partial_change_id_match")
        + options()
        + change_query_test_data(
            "other",
            depends_on=["I84d1dd2e16123d7bae3743caad05d5456a6a696"],
        )
        + get_dependency_status_test_data(
            "other",
            "I84d1dd2e16123d7bae3743caad05d5456a6a696",
            "myProject~3965",
            returned_change_id="I84d1dd2e16123d7bae3743caad05d5456a6a6964",
        )
        + send_comments("other", "myProject~3965")
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.send comments",
        )
    )

    yield (
        api.test("test_missing_revision_skipped")
        + options()
        + change_query_test_data("other", missing_revision=True)
        + api.post_process(
            post_process.StepTextContains,
            "other.change myProject~3965",
            ["missing revision info; skipping change for this iteration"],
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_dependency_missing_revision_skipped")
        + options()
        + change_query_test_data("other", depends_on=["Iabcdef"])
        + get_dependency_status_test_data(
            "other",
            "Iabcdef",
            "myProject~3965",
            dep_host="other",
            submitted=False,
            missing_revision=True,
        )
        + api.post_process(
            post_process.StepTextContains,
            "other.change myProject~3965",
            [
                "Change Iabcdef is missing revision info; skipping change for this iteration"
            ],
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_valid_current_revision_empty_revisions_skipped")
        + options()
        + change_query_test_data("other", empty_revisions=True)
        + api.post_process(
            post_process.StepTextContains,
            "other.change myProject~3965",
            ["missing revision info; skipping change for this iteration"],
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # A host that can't be queried is skipped, and other hosts are still
    # processed.
    yield (
        api.test("inaccessible_host_skipped")
        + options()
        + api.step_data("fuchsia.get changes", retcode=2)
        + change_query_test_data("other", depends_on=["Iabcdef"])
        + get_dependency_status_test_data(
            "other", "Iabcdef", "myProject~3965", dep_host="other"
        )
        + api.post_process(
            post_process.StepTextEquals,
            "fuchsia",
            "failed to query fuchsia-review.googlesource.com; "
            "skipping host for this iteration",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # A change whose dependency is on a host that can't be queried is skipped.
    # The host is then skipped for the rest of the iteration without querying
    # it again.
    yield (
        api.test("inaccessible_dependency_host_skipped")
        + options()
        + change_query_test_data("fuchsia", depends_on=["other:I12345"])
        + api.step_data(
            "fuchsia.change myProject~3965.get dependency status for other:I12345",
            retcode=2,
        )
        + api.post_process(
            post_process.StepTextEquals,
            "fuchsia.change myProject~3965",
            "failed to query other-review.googlesource.com; "
            "skipping change for this iteration",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "fuchsia.change myProject~3965.set Dependencies-Satisfied +1",
        )
        # The test seed processes fuchsia before other.
        + api.post_process(post_process.DoesNotRun, "other.get changes")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_submission_rolls_into_common_dest")
        + options(rollers=default_rollers())
        + change_query_test_data("other", depends_on=["fuchsia: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            roll_changes=[
                "https://fuchsia-review.googlesource.com/c/integration/+/54321"
            ],
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "fuchsia-review.googlesource.com",
            "54321",
            project="integration",
        )
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
    )

    # Tags may reference the roller build rather than the roll CL. The roll CLs
    # are read from the build's gerrit_changes output property, skipping dry
    # runs. A build that can't be fetched is ignored.
    yield (
        api.test("test_submission_roll_complete_build_id")
        + options(rollers=pigweed_rollers())
        + change_query_test_data("other", depends_on=["fuchsia: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            roll_changes=["b111", "b8666193822084371713"],
        )
        + api.step_data(
            "other.change myProject~3965.get roll build b111",
            api.json.output_stream(
                {"responses": [{"error": {"code": 5, "message": "not found"}}]},
                retcode=1,
            ),
        )
        + get_roll_build_test_data(
            "other",
            "myProject~3965",
            8666193822084371713,
            gerrit_changes=[
                {
                    "change_id": "pigweed/kudzu~main~Idryrun",
                    "dry_run": True,
                    "host": "pigweed-review.googlesource.com",
                },
                {
                    "change_id": "pigweed/kudzu~main~I4463",
                    "dry_run": False,
                    "host": "pigweed-review.googlesource.com",
                },
            ],
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "pigweed-review.googlesource.com",
            "pigweed/kudzu~main~I4463",
            project="pigweed/kudzu",
        )
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.get change details for "
            "https://pigweed-review.googlesource.com/pigweed/kudzu~main~Idryrun",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # A tag may list multiple comma-separated entries, each processed as if it
    # were in its own tag. Here the first roll CL doesn't lead to the target,
    # the first build has no roll CLs, and the last build's roll CL does.
    yield (
        api.test("test_submission_roll_complete_multiple_entries")
        + options(rollers=pigweed_rollers())
        + change_query_test_data("other", depends_on=["fuchsia: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            roll_changes=[
                "https://fuchsia-review.googlesource.com/54321,b111, b222",
            ],
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "fuchsia-review.googlesource.com",
            "54321",
            project="unrelated",
        )
        + get_roll_build_test_data("other", "myProject~3965", 111, gerrit_changes=[])
        + get_roll_build_test_data(
            "other",
            "myProject~3965",
            222,
            gerrit_changes=[
                {
                    "change_id": "pigweed/kudzu~main~I4463",
                    "host": "pigweed-review.googlesource.com",
                },
            ],
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "pigweed-review.googlesource.com",
            "pigweed/kudzu~main~I4463",
            project="pigweed/kudzu",
        )
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.get change details for "
            "https://fuchsia-review.googlesource.com/54321",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.get roll build b111",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_submission_with_old_roll_tag")
        + options(rollers=default_rollers())
        + change_query_test_data("other", depends_on=["fuchsia: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            old_roll_tag=True,
        )
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_not_rolled")
        + options(rollers=default_rollers())
        + change_query_test_data("other", depends_on=["fuchsia: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "other.change myProject~3965",
            "Waiting for https://fuchsia-review.googlesource.com/c/myProject/+/13532 "
            "to roll into https://fuchsia.googlesource.com/integration",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_roll_change_details_failure")
        + options(rollers=default_rollers())
        + change_query_test_data("other", depends_on=["fuchsia: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            roll_changes=[
                "https://fuchsia-review.googlesource.com/c/integration/+/54321"
            ],
        )
        + api.step_data(
            (
                "other.change myProject~3965."
                "get change details for https://fuchsia-review.googlesource.com/54321"
            ),
            retcode=1,
        )
        + api.step_data(
            (
                "other.change myProject~3965."
                "get change details for https://fuchsia-review.googlesource.com/54321 (2)"
            ),
            retcode=1,
        )
        + api.step_data(
            (
                "other.change myProject~3965."
                "get change details for https://fuchsia-review.googlesource.com/54321 (3)"
            ),
            retcode=1,
        )
        + api.post_process(
            post_process.StepTextEquals,
            "other.change myProject~3965",
            "Waiting for https://fuchsia-review.googlesource.com/c/myProject/+/13532 "
            "to roll into https://fuchsia.googlesource.com/integration",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_submission_source_rolls_into_dep")
        + options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://fuchsia.googlesource.com/myProject",
                )
            ]
        )
        + change_query_test_data("other", depends_on=["fuchsia: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
        )
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_wait_for_rolls_into_common_dest")
        + options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://fuchsia.googlesource.com/submodule",
                    dest_repo="https://fuchsia.googlesource.com/fuchsia",
                ),
                gds_options.Options.Roller(
                    source_repo="https://fuchsia.googlesource.com/fuchsia",
                    dest_repo="https://fuchsia.googlesource.com/integration",
                ),
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://fuchsia.googlesource.com/integration",
                ),
            ]
        )
        + change_query_test_data("other", depends_on=["fuchsia: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            project="submodule",
            roll_changes=["https://fuchsia-review.googlesource.com/c/fuchsia/+/11111"],
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "fuchsia-review.googlesource.com",
            "11111",
            project="fuchsia",
            roll_change="https://fuchsia-review.googlesource.com/c/integration/+/22222",
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "fuchsia-review.googlesource.com",
            "22222",
            project="integration",
        )
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_submission_no_common_dest")
        + options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/destA",
                ),
                gds_options.Options.Roller(
                    source_repo="https://fuchsia.googlesource.com/myProject",
                    dest_repo="https://fuchsia.googlesource.com/destB",
                ),
            ]
        )
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=False
        )
        + get_dependency_status_test_data(
            "other", "I12345", "myProject~3965", dep_host="fuchsia"
        )
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.send no auto-submit comments",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_no_common_dest_remove_auto_submit")
        + options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/destA",
                ),
                gds_options.Options.Roller(
                    source_repo="https://fuchsia.googlesource.com/myProject",
                    dest_repo="https://fuchsia.googlesource.com/destB",
                ),
            ]
        )
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other", "I12345", "myProject~3965", dep_host="fuchsia"
        )
        + send_no_auto_submit_comments("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.send no auto-submit comments",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Each host's own auto-submit label is checked: the "other" change has its
    # host's label approved, but the "fuchsia" dependency only has the "other"
    # host's label approved, so it's the only one asked to enable Auto-Submit.
    yield (
        api.test("host_configs_atomic_per_host_auto_submit_label")
        + host_configs_options()
        + change_query_test_data(
            "other",
            depends_on=["fuchsia: I12345"],
            auto_submit=True,
            auto_submit_label="Other-Auto-Submit",
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
            auto_submit=True,
            auto_submit_label="Other-Auto-Submit",
        )
        + api.post_process(
            set_review_for_change,
            "other.change myProject~3965.send auto-submit comments",
            "I12345",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.send auto-submit comments (2)",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("host_configs_no_common_dest_remove_auto_submit")
        + host_configs_options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/destA",
                ),
            ]
        )
        + change_query_test_data(
            "other",
            depends_on=["fuchsia: I12345"],
            auto_submit=True,
            auto_submit_label="Other-Auto-Submit",
        )
        + get_dependency_status_test_data(
            "other", "I12345", "myProject~3965", dep_host="fuchsia"
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.send no auto-submit comments",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # A host listed in both gerrit_hosts and gerrit_host_configs uses the label
    # from gerrit_host_configs rather than the legacy "Fuchsia-Auto-Submit".
    yield (
        api.test("host_configs_override_gerrit_hosts")
        + api.properties(
            InputProperties(
                gerrit_dependency_satisfy_options=gds_options.Options(
                    gerrit_hosts=[
                        "fuchsia-review.googlesource.com",
                        "other-review.googlesource.com",
                    ],
                    gerrit_host_configs=[
                        gds_options.Options.GerritHostConfig(
                            name="other-review.googlesource.com",
                            auto_submit_label="Other-Auto-Submit",
                        ),
                    ],
                    rollers=[
                        gds_options.Options.Roller(
                            source_repo="https://other.googlesource.com/myProject",
                            dest_repo="https://other.googlesource.com/destA",
                        ),
                    ],
                )
            )
        )
        + change_query_test_data(
            "other",
            depends_on=["fuchsia: I12345"],
            auto_submit=True,
            auto_submit_label="Other-Auto-Submit",
        )
        + get_dependency_status_test_data(
            "other", "I12345", "myProject~3965", dep_host="fuchsia"
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.send no auto-submit comments",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("host_configs_missing_auto_submit_label", status="INFRA_FAILURE")
        + host_configs_options(other_auto_submit_label="")
        + api.post_process(
            post_process.SummaryMarkdownRE,
            "missing auto_submit_label",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_no_rollers_configured")
        + options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/unrelated",
                    dest_repo="https://fuchsia.googlesource.com/unrelated",
                ),
            ]
        )
        + change_query_test_data(
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other", "I12345", "myProject~3965", dep_host="fuchsia"
        )
        + send_no_auto_submit_comments("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.send no auto-submit comments",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_multiple_distinct_common_destinations_partial_roll")
        + options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/destX",
                ),
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/destY",
                ),
                gds_options.Options.Roller(
                    source_repo="https://fuchsia.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/destX",
                ),
                gds_options.Options.Roller(
                    source_repo="https://fuchsia.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/destY",
                ),
            ]
        )
        + change_query_test_data("other", depends_on=["fuchsia: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            roll_changes=["https://other-review.googlesource.com/c/destX/+/1001"],
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "other-review.googlesource.com",
            "1001",
            project="destX",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "other.change myProject~3965",
            "Waiting for https://fuchsia-review.googlesource.com/c/myProject/+/13532 "
            "to roll into https://other.googlesource.com/destY",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_multiple_distinct_common_destinations_all_rolled")
        + options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/destX",
                ),
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/destY",
                ),
                gds_options.Options.Roller(
                    source_repo="https://fuchsia.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/destX",
                ),
                gds_options.Options.Roller(
                    source_repo="https://fuchsia.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/destY",
                ),
            ]
        )
        + change_query_test_data("other", depends_on=["fuchsia: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            roll_changes=[
                "https://other-review.googlesource.com/c/destX/+/1001",
                "https://other-review.googlesource.com/c/destY/+/1002",
            ],
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "other-review.googlesource.com",
            "1001",
            project="destX",
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "other-review.googlesource.com",
            "1002",
            project="destY",
        )
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_cyclic_roll_loop_prevented")
        + options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/repoA",
                    dest_repo="https://other.googlesource.com/repoB",
                ),
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/repoB",
                    dest_repo="https://other.googlesource.com/repoA",
                ),
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/repoB",
                    dest_repo="https://other.googlesource.com/repoDest",
                ),
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/repoDest",
                ),
            ]
        )
        + change_query_test_data("other", depends_on=["other: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="other",
            project="repoA",
            roll_changes=["https://other-review.googlesource.com/c/repoB/+/101"],
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "other-review.googlesource.com",
            "101",
            project="repoB",
            roll_change="https://other-review.googlesource.com/c/repoA/+/102",
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "other-review.googlesource.com",
            "102",
            project="repoA",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_minimal_common_dest_satisfied_without_waiting_for_downstream")
        + options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/repoA",
                    dest_repo="https://other.googlesource.com/repoM",
                ),
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/repoM",
                    dest_repo="https://other.googlesource.com/repoIntegration",
                ),
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/repoM",
                ),
            ]
        )
        + change_query_test_data("other", depends_on=["other: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="other",
            project="repoA",
            roll_changes=["https://other-review.googlesource.com/c/repoM/+/101"],
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "other-review.googlesource.com",
            "101",
            project="repoM",
        )
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_same_repo_dependency_with_rollers_configured")
        + options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/repoA",
                    dest_repo="https://other.googlesource.com/repoB",
                ),
            ]
        )
        + change_query_test_data("other", depends_on=["other: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="other",
            project="myProject",
        )
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_roll_edge_cases_and_invalid_tags")
        + options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/repoA",
                    dest_repo="https://other.googlesource.com/repoB",
                ),
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/repoB",
                    dest_repo="https://other.googlesource.com/repoDest",
                ),
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/repoDest",
                ),
            ]
        )
        + change_query_test_data("other", depends_on=["other: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="other",
            project="repoA",
            roll_changes=[
                "",
                "https://other-review.googlesource.com/c/repoB/+/notadigit",
                "https://other-review.googlesource.com/c/repoB/+/888",
                "https://other-review.googlesource.com/c/unrelated/+/999",
                "https://other-review.googlesource.com/c/repoB/+/101",
                "https://other-review.googlesource.com/c/repoB/+/101",
                "https://other-review.googlesource.com/c/repoB/+/102",
            ],
        )
        + api.step_data(
            "other.change myProject~3965.get change details for https://other-review.googlesource.com/888",
            api.json.output({}),
        )
        + api.step_data(
            "other.change myProject~3965.get change details for https://other-review.googlesource.com/999",
            api.json.output({"project": "unrelated"}),
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "other-review.googlesource.com",
            "101",
            project="repoB",
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "other-review.googlesource.com",
            "102",
            project="repoB",
            roll_change="https://other-review.googlesource.com/c/repoDest/+/201",
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "other-review.googlesource.com",
            "201",
            project="repoDest",
        )
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_submission_dep_rolls_into_source_not_rolled")
        + options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://fuchsia.googlesource.com/submodule",
                    dest_repo="https://other.googlesource.com/myProject",
                ),
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://fuchsia.googlesource.com/integration",
                ),
            ]
        )
        + change_query_test_data("other", depends_on=["fuchsia: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            project="submodule",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "other.change myProject~3965",
            "Waiting for https://fuchsia-review.googlesource.com/c/submodule/+/13532 "
            "to roll into https://other.googlesource.com/myProject",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_submission_dep_rolls_into_source_rolled")
        + options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://fuchsia.googlesource.com/submodule",
                    dest_repo="https://other.googlesource.com/myProject",
                ),
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://fuchsia.googlesource.com/integration",
                ),
            ]
        )
        + change_query_test_data("other", depends_on=["fuchsia: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            project="submodule",
            roll_changes=["https://other-review.googlesource.com/c/myProject/+/101"],
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "other-review.googlesource.com",
            "101",
            project="myProject",
        )
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_has_change_rolled_prunes_branch_not_reaching_target")
        + options(
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/repoA",
                    dest_repo="https://other.googlesource.com/deadEnd",
                ),
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/repoA",
                    dest_repo="https://other.googlesource.com/myProject",
                ),
                gds_options.Options.Roller(
                    source_repo="https://other.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/repoIntegration",
                ),
            ]
        )
        + change_query_test_data("other", depends_on=["other: I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="other",
            project="repoA",
            roll_changes=[
                "https://other-review.googlesource.com/c/deadEnd/+/901",
                "https://other-review.googlesource.com/c/myProject/+/101",
            ],
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "other-review.googlesource.com",
            "901",
            project="deadEnd",
        )
        + get_roll_change_details_test_data(
            "other",
            "myProject~3965",
            "other-review.googlesource.com",
            "101",
            project="myProject",
        )
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.get change details for https://other-review.googlesource.com/901",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.get change details for https://other-review.googlesource.com/101",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    def pass_through_options(
        *extra_projects: gds_options.Options.PassThroughProject,
    ) -> recipe_test_api.TestData:
        # The pass-through project's host isn't otherwise watched.
        return options(
            pass_through_projects=[
                gds_options.Options.PassThroughProject(
                    host="helper-review.googlesource.com", project="helpers"
                ),
                *extra_projects,
            ]
        )

    def pass_through_status_test_data(
        change_id: str, depends_on: Iterable[str], **kwargs: Any
    ) -> recipe_test_api.TestData:
        return get_dependency_status_test_data(
            "other",
            change_id,
            "myProject~3965",
            dep_host="helper",
            project="helpers",
            submitted=False,
            depends_on=depends_on,
            **kwargs,
        )

    def check_comment(
        check: Any, steps: dict[str, Any], step_name: str, tag: str, text: str
    ) -> None:
        """Checks the tag and message of a comment posted by a step."""
        cmd = steps[step_name].cmd
        input_json = json.loads(cmd[cmd.index("-input") + 1])["input"]
        check(input_json["tag"] == tag)
        check(text in input_json["message"])

    # A dependency on a pass-through change is replaced by the pass-through
    # change's dependencies, including those of other pass-through changes it
    # depends on, even if they depend on each other in a cycle.
    yield (
        api.test("pass_through_followed")
        + pass_through_options()
        + change_query_test_data("other", depends_on=["helper:Ihelper1"])
        + pass_through_status_test_data(
            "Ihelper1", depends_on=["fuchsia:I12345", "Ihelper2"]
        )
        + get_dependency_status_test_data(
            "other", "I12345", "myProject~3965", dep_host="fuchsia"
        )
        + pass_through_status_test_data(
            "Ihelper2", depends_on=["Ihelper1", "other:I67890"]
        )
        + get_dependency_status_test_data(
            "other",
            "I67890",
            "myProject~3965",
            dep_host="other",
            # Footers of one-way dependencies are only looked up if they may
            # reference a pass-through change.
            depends_on=["Iunrelated"],
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.get dependency status for other:Iunrelated",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.get dependency status for other:I67890",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # The pass-through change's dependencies must still be satisfied.
    yield (
        api.test("pass_through_dependency_not_merged")
        + pass_through_options()
        + change_query_test_data("other", depends_on=["helper:Ihelper1"])
        + pass_through_status_test_data("Ihelper1", depends_on=["fuchsia:I12345"])
        + get_dependency_status_test_data(
            "other", "I12345", "myProject~3965", dep_host="fuchsia", submitted=False
        )
        + api.post_process(
            post_process.StepTextEquals,
            "other.change myProject~3965",
            "dependency not satisfied",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # An abandoned pass-through change is an unsatisfied dependency, and its
    # footers aren't followed.
    yield (
        api.test("pass_through_abandoned")
        + pass_through_options()
        + change_query_test_data("other", depends_on=["helper:Ihelper1"])
        + pass_through_status_test_data(
            "Ihelper1", depends_on=["fuchsia:I12345"], status="ABANDONED"
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.get dependency status for fuchsia:I12345",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "other.change myProject~3965",
            "dependency not satisfied",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Bad footers on a pass-through change are reported on the depending
    # change, which keeps getting re-checked since the pass-through change can
    # be fixed without updating the depending change.
    yield (
        api.test("pass_through_bad_footer")
        + pass_through_options()
        + change_query_test_data("other", depends_on=["helper:Ihelper1"])
        + pass_through_status_test_data("Ihelper1", depends_on=["123"])
        + api.post_process(
            check_comment,
            "other.change myProject~3965.send comments",
            BAD_DEPENDS_ON_MAYBE_TRANSIENT_TAG,
            "`123` (from pass-through change "
            "https://helper-review.googlesource.com/c/helpers/+/13532) is not a "
            "valid Depends-on format.",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Only pass-through changes may be referenced on a pass-through project's
    # host if it's not otherwise watched.
    yield (
        api.test("pass_through_host_other_project")
        + pass_through_options()
        + change_query_test_data("other", depends_on=["helper:I12345"])
        + get_dependency_status_test_data(
            "other", "I12345", "myProject~3965", dep_host="helper"
        )
        + api.post_process(
            check_comment,
            "other.change myProject~3965.send comments",
            BAD_DEPENDS_ON_TAG,
            "`I12345` uses an invalid Gerrit host shortname 'helper'.",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Pass-through changes on watched hosts aren't voted on.
    yield (
        api.test("pass_through_change_skipped")
        + pass_through_options(
            gds_options.Options.PassThroughProject(
                host="other-review.googlesource.com", project="helpers"
            ),
        )
        + change_query_test_data(
            "other", depends_on=["fuchsia:I12345"], project="helpers"
        )
        + api.post_process(post_process.DoesNotRun, "other.change myProject~3965")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Circular dependencies are detected through pass-through changes in both
    # directions.
    yield (
        api.test("pass_through_circular")
        + pass_through_options()
        + change_query_test_data("other", depends_on=["helper:Ihelper1"])
        + pass_through_status_test_data("Ihelper1", depends_on=["fuchsia:I12345"])
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.send auto-submit comments",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("pass_through_missing_project", status="INFRA_FAILURE")
        + pass_through_options(
            gds_options.Options.PassThroughProject(
                host="other-review.googlesource.com"
            ),
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            "must set both host and project",
        )
        + api.post_process(post_process.DropExpectation)
    )
