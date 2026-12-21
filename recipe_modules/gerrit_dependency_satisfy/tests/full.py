# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.


from __future__ import annotations

import datetime
import json
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from google.protobuf import json_format, struct_pb2, timestamp_pb2

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.go.chromium.org.luci.cv.api.v0 import (
    run as run_pb,
    service_runs as service_runs_pb,
)
from PB.recipe_engine import result as result_pb2
from PB.recipe_modules.fuchsia.gerrit_dependency_satisfy import options as gds_options
from PB.recipe_modules.fuchsia.gerrit_dependency_satisfy.tests.full import (
    InputProperties,
)

from RECIPE_MODULES.fuchsia import (
    gerrit_auto_submit as gerrit_auto_submit_module,
    gerrit_dependency_satisfy as gerrit_dependency_satisfy_module,
    git as git_module,
    gitiles as gitiles_module,
    jiri as jiri_module,
    tree_status as tree_status_module,
)
from RECIPE_MODULES.fuchsia.gerrit_dependency_satisfy.api import (
    BAD_DEPENDS_ON_MAYBE_TRANSIENT_TAG,
    BAD_DEPENDS_ON_TAG,
    DEST_HALF_LANDED_TAG,
    DEST_PIN_HANDED_OFF_TAG,
    DEST_SUBMIT_REQUIREMENTS_TAG,
    DEST_TAKEOVER_CV_EXPIRED_TAG,
    HALF_LANDED_PAIRS_PROPERTY,
    MERGE_CONFLICT_TAG,
    TRYJOB_REUSE_MODE_RESTRICTED_TAG,
    _takeover_placeholder_rev,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    json as json_module,
    luci_config as luci_config_module,
    properties as properties_module,
    proto as proto_module,
    raw_io as raw_io_module,
    time as time_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gerrit_dependency_satisfy: gerrit_dependency_satisfy_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    gerrit_auto_submit: gerrit_auto_submit_module.TEST_API
    git: git_module.TEST_API
    gitiles: gitiles_module.TEST_API
    jiri: jiri_module.TEST_API
    json: json_module.TEST_API
    luci_config: luci_config_module.TEST_API
    properties: properties_module.TEST_API
    proto: proto_module.TEST_API
    raw_io: raw_io_module.TEST_API
    time: time_module.TEST_API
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


def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    return api.gerrit_dependency_satisfy(
        opts=props.gerrit_dependency_satisfy_options,
        dry_run=props.dry_run,
    )


def set_review_for_change(
    check: Any,
    steps: dict[str, Any],
    step_name: str,
    change_id: str,
    *,
    labels: dict[str, int] | None = None,
    revision_id: str | None = None,
    tag: str | None = None,
) -> None:
    """Checks that a `gerrit set-review` step targets the given change (and fields)."""
    cmd = steps[step_name].cmd
    input_json = json.loads(cmd[cmd.index("-input") + 1])
    check(input_json["change_id"] == change_id)
    if labels is not None:
        check(input_json["input"]["labels"] == labels)
    if revision_id is not None:
        check(input_json["revision_id"] == revision_id)
    if tag is not None:
        check(input_json["input"].get("tag") == tag)


def submit_for_change(
    check: Any, steps: dict[str, Any], step_name: str, change_id: str
) -> None:
    """Checks that a `gerrit submit` step targets the given change."""
    cmd = steps[step_name].cmd
    input_json = json.loads(cmd[cmd.index("-input") + 1])
    check(input_json["change_id"] == change_id)


def query_options_contain(
    check: Any,
    steps: dict[str, Any],
    step_name: str,
    option: str,
) -> None:
    """Checks that a `gerrit change-detail` step requests a given Gerrit option."""
    cmd = steps[step_name].cmd
    input_json = json.loads(cmd[cmd.index("-input") + 1])
    check(option in input_json["params"]["o"])


def check_revision_id(
    check: Any,
    steps: dict[str, Any],
    step_name: str,
    expected_revision_id: str,
) -> None:
    """Checks that a `gerrit` step targets `expected_revision_id`."""
    cmd = steps[step_name].cmd
    input_json = json.loads(cmd[cmd.index("-input") + 1])
    check(input_json["revision_id"] == expected_revision_id)


def check_comment(
    check: Any,
    steps: dict[str, Any],
    step_name: str,
    tag: str,
    text: str,
    *,
    absent_text: str | None = None,
) -> None:
    """Checks the tag and message of a comment posted by a step."""
    cmd = steps[step_name].cmd
    input_json = json.loads(cmd[cmd.index("-input") + 1])["input"]
    check(input_json["tag"] == tag)
    check(text in input_json["message"])
    if absent_text is not None:
        check(absent_text not in input_json["message"])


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
        allowed_reuse_modes: Sequence[str] | None = None,
        tryjob_builder: str | None = None,
        force_tryjob_lookup: bool = False,
        iteration: int | None = None,
        mode: str = "",
    ) -> recipe_test_api.TestData:
        tryjob_invocations = [
            api.gerrit_auto_submit.tryjob_invocation(
                disable_reuse=tryjob_disable_reuse,
                builder=tryjob_builder,
            )
        ]
        if has_runs:
            runs = list(extra_leading_runs) + [
                run_pb.Run(
                    id="projects/prj/runs/3",
                    cls=[run_pb.GerritChange(patchset=patchset)],
                    status=(
                        run_pb.Run.SUCCEEDED if cv_runs_succeed else run_pb.Run.FAILED
                    ),
                    mode=mode,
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
        iter_prefix = f"{iteration}." if iteration is not None else ""
        prefix = f"{iter_prefix}{gerrit_host}.change {parent_change_id}"
        data = api.step_data(
            f"{prefix}.fetch {cv_project} CV status for {dep_host}-review.googlesource.com/{change_id}.request page 1",
            stdout=api.proto.output(service_runs_pb.SearchRunsResponse(runs=runs)),
        )
        # The tryjobs are only looked up for a passing run on the latest
        # patchset when tryjob reuse is allowed (or when reuse is not required).
        if (
            expect_tryjob_lookup
            and has_runs
            and cv_runs_succeed
            and (force_tryjob_lookup or (patchset == 2 and not tryjob_disable_reuse))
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
                            create_time=tryjob_create_time,
                            allowed_reuse_modes=allowed_reuse_modes,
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
    ) -> recipe_test_api.TestData:
        message = "\n".join(
            [
                "Implementing Feature X",
                "",
                "Bug: 123456",
                "Change-Id: I8473b95934b5732ac55d26311a706c9c2bde9939",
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
        submit_requirements: list[dict[str, Any]] | None = None,
        num_changes: int = 1,
        returned_change_id: str | None = None,
        missing_revision: bool = False,
        project: str = "myProject",
        roll_changes: Iterable[str] | None = None,
        old_roll_tag: bool = False,
        status: str | None = None,
        mega_cq: bool = False,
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
        if mega_cq:
            labels["Mega-CQ"] = {"approved": {"_account_id": 3873}}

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
                "submit_requirements": (
                    submit_requirements
                    if submit_requirements is not None
                    else [
                        {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                        {
                            "status": (
                                "SATISFIED"
                                if submit_requirements_satisfied
                                else "UNSATISFIED"
                            ),
                            "name": "API-Review",
                        },
                    ]
                ),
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

    def send_comments(
        gerrit_host: str, parent_change_id: str, iteration: int | None = None
    ) -> recipe_test_api.TestData:
        return api.step_data(
            f"{get_step_prefix(gerrit_host, iteration)}.change {parent_change_id}.send comments",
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
        api.test("test_atomic_changes_missing_submit_requirements")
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
            submit_requirements=[],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "other.change myProject~3965",
            "pending submit requirements",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_atomic_changes_submit_requirement_error")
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
            submit_requirements=[
                {"status": "ERROR", "name": "Code-Owners"},
                {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
            ],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "other.change myProject~3965",
            "pending submit requirements",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("test_atomic_changes_fulfilled_submit_requirement_statuses")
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
            submit_requirements=[
                {"status": "SATISFIED", "name": "Code-Review"},
                {"status": "OVERRIDDEN", "name": "Code-Owners"},
                {"status": "NOT_APPLICABLE", "name": "API-Review"},
                {"status": "FORCED", "name": "Review-Enforcement"},
                {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
            ],
        )
        + fetch_cv_run_test_data("other", "13532", "myProject~3965")
        + fetch_cv_run_test_data("other", "3965", "myProject~3965", dep_host="other")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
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
        name: str, retriggers: bool = False, mega_cq: bool = False, **cv_kwargs: Any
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
                mega_cq=mega_cq,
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

    # A dry-run tryjob whose CV output `modeAllowlist` excludes FULL_RUN (for
    # example because active exoneration occurred) stalls atomic submission and
    # posts an explanatory comment naming the blocked build rather than letting
    # one sibling submit early.
    yield (
        atomic_tryjob_test(
            "test_atomic_changes_mode_allowlist_blocks_submission",
            allowed_reuse_modes=["DRY_RUN", "NEW_PATCHSET_RUN"],
            tryjob_builder="turquoise/try/core.x64-asan",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "other.change myProject~3965",
            "passing CV run has tryjobs CV will not reuse in FULL_RUN "
            "for fuchsia-review.googlesource.com/13532",
        )
        + api.post_process(
            check_comment,
            "other.change myProject~3965.send tryjob reuse mode restricted comment",
            TRYJOB_REUSE_MODE_RESTRICTED_TAG,
            "- core.x64-asan "
            f"(https://cr-buildbucket.appspot.com/build/{api.gerrit_auto_submit.TRYJOB_BUILD_ID})",
        )
        + api.post_process(
            check_comment,
            "other.change myProject~3965.send tryjob reuse mode restricted comment",
            TRYJOB_REUSE_MODE_RESTRICTED_TAG,
            "No-Test-Exoneration: true",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # When `modeAllowlist` includes FULL_RUN, CV will reuse the tryjob on CQ+2
    # so atomic submission proceeds normally.
    yield (
        api.test("test_atomic_changes_mode_allowlist_allows_full_run")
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
            allowed_reuse_modes=["DRY_RUN", "FULL_RUN"],
        )
        + fetch_cv_run_test_data("other", "3965", "myProject~3965", dep_host="other")
        + set_cq_plus_one("other", "myProject~3965", set_cq_plus_one=False)
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.send tryjob reuse mode restricted comment",
        )
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # When Mega-CQ+1 is approved, CV submits with CQ_MODE_MEGA_FULL_RUN, so a
    # tryjob allowing only FULL_RUN still blocks atomic submission.
    yield (
        atomic_tryjob_test(
            "test_atomic_changes_mega_cq_mode_allowlist_blocks_submission",
            mega_cq=True,
            allowed_reuse_modes=["DRY_RUN", "FULL_RUN"],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "other.change myProject~3965",
            "passing CV run has tryjobs CV will not reuse in CQ_MODE_MEGA_FULL_RUN "
            "for fuchsia-review.googlesource.com/13532",
        )
        + api.post_process(
            check_comment,
            "other.change myProject~3965.send tryjob reuse mode restricted comment",
            TRYJOB_REUSE_MODE_RESTRICTED_TAG,
            "- https://cr-buildbucket.appspot.com/build/"
            f"{api.gerrit_auto_submit.TRYJOB_BUILD_ID}",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Once mode-restricted tryjobs age past CV's 24h reuse limit,
    # cl-deps-checker retriggers CQ+1 so the fresh dry run can run cleanly.
    yield atomic_tryjob_test(
        "test_atomic_changes_mode_allowlist_expired_tryjobs_retrigger",
        retriggers=True,
        allowed_reuse_modes=["DRY_RUN", "NEW_PATCHSET_RUN"],
        tryjob_create_time=TEST_NOW - datetime.timedelta(hours=25),
    ) + api.post_process(
        post_process.StepTextEquals,
        "other.change myProject~3965",
        "Presubmit-Verified tryjobs too old to reuse "
        "for fuchsia-review.googlesource.com/13532",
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

    # Both a repo group and a source-dest pin_config roller would allow this
    # circular dependency, but disable_atomic_commits takes precedence over both.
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
            rollers=[
                gds_options.Options.Roller(
                    source_repo="https://fuchsia.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/myProject",
                    pin_config=gds_options.Options.PinConfig(
                        manifest="manifests/third_party/all",
                        element_type="project",
                        element_name="myProject",
                    ),
                ),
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
            "other.change myProject~3965.fetch dest change details",
            "other.change myProject~3965.submit source change",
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
        api.test("inaccessible_host_skipped", status="INFRA_FAILURE")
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
        api.test("inaccessible_dependency_host_skipped", status="INFRA_FAILURE")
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
            "other", depends_on=["fuchsia: I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other", "I12345", "myProject~3965", dep_host="fuchsia"
        )
        + set_satisfied("other", "myProject~3965")
        + api.post_process(
            post_process.MustRun,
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
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
            auto_submit=False,
        )
        # Only the dependency is asked to enable Auto-Submit; the "other"
        # change would be too if its host still used "Fuchsia-Auto-Submit".
        + api.post_process(
            set_review_for_change,
            "other.change myProject~3965.send auto-submit comments",
            "I12345",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.send auto-submit comments (2)",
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

    bot_account = "cl-deps-checker@fuchsia-infra.iam.gserviceaccount.com"
    dest_cid = "I8473b95934b5732ac55d26311a706c9c2bde9939"
    source_cid = "I12345"
    dest_rev = "27cc4558b5a3d3387dd11ee2df7a117e7e581822"
    takeover_rev = f"takeover-{dest_rev}"
    source_rev = "deadbeef1234567890abcdef1234567890abcdef"
    takeover_placeholder_rev = _takeover_placeholder_rev(dest_rev, source_rev)
    merged_source_rev = "cafebabe9876543210fedcba9876543210fedcba"
    old_pin_rev = "1111222233334444555566667777888899990000"
    dest_prefix = "fuchsia.change fuchsia~3965"
    dest_tree_nest = f"{dest_prefix}.check tree status for fuchsia/3965"
    source_tree_nest = f"{dest_prefix}.check tree status for fuchsia/13532"

    mock_cq_cfg = (
        "config_groups {\n"
        '  name: "fuchsia"\n'
        "  verifiers {\n"
        '    tree_status { tree_name: "fuchsia" }\n'
        "  }\n"
        "}\n"
        "config_groups {\n"
        '  name: "no-tree-group"\n'
        "}\n"
    )

    def source_dest_options(
        *,
        element_type: str = "project",
        update_submodule: bool = True,
        send_comment: bool = True,
        dry_run: bool = False,
        repeat_duration_seconds: int = 0,
        extra_rollers: Sequence[gds_options.Options.Roller] = (),
    ) -> recipe_test_api.TestData:
        return api.properties(
            InputProperties(
                gerrit_dependency_satisfy_options=gds_options.Options(
                    gerrit_hosts=[
                        "fuchsia-review.googlesource.com",
                        "other-review.googlesource.com",
                    ],
                    repeat_duration_seconds=repeat_duration_seconds,
                    rollers=[
                        # A co-existing non-pin_config roller on the same edge
                        # (e.g. bazel_git_roller) must not interfere with the
                        # unique pin_config roller.
                        gds_options.Options.Roller(
                            source_repo="https://fuchsia.googlesource.com/third_party/luci-go",
                            dest_repo="https://fuchsia.googlesource.com/fuchsia",
                            builder="luci-go-bazel-roller",
                        ),
                        gds_options.Options.Roller(
                            source_repo="https://fuchsia.googlesource.com/third_party/luci-go",
                            dest_repo="https://fuchsia.googlesource.com/fuchsia",
                            pin_config=gds_options.Options.PinConfig(
                                manifest="manifests/third_party/all",
                                element_type=element_type,
                                element_name="third_party/luci-go",
                                update_submodule=update_submodule,
                                send_comment=send_comment,
                            ),
                        ),
                        *extra_rollers,
                    ],
                ),
                dry_run=dry_run,
            )
        )

    def dest_change_dict(
        *,
        status: str = "NEW",
        auto_submit: bool = True,
        mega_cq: bool = False,
        uploader_id: int = 3873,
        uploader_email: str = "author@google.com",
        current_revision: str = dest_rev,
        current_revision_number: int = 2,
        revision_kind: str = "REWORK",
        extra_revisions: dict[str, Any] | None = None,
        submit_requirements: list[dict[str, Any]] | None = None,
        messages: list[dict[str, Any]] | None = None,
        extra_footers: str = "",
        trailing_text: str = "",
    ) -> dict[str, Any]:
        message = (
            "Update dest feature\n\n"
            "Bug: 123456\n"
            f"Depends-on: fuchsia:{source_cid}\n"
            f"{extra_footers}"
            f"Change-Id: {dest_cid}\n"
            f"{trailing_text}"
        )
        labels: dict[str, Any] = {
            "Fuchsia-Auto-Submit": (
                {"approved": {"_account_id": 3873}} if auto_submit else {}
            ),
        }
        if mega_cq:
            labels["Mega-CQ"] = {"approved": {"_account_id": 3873}}
        revisions: dict[str, Any] = dict(extra_revisions or {})
        revisions[current_revision] = {
            "_number": current_revision_number,
            "kind": revision_kind,
            "ref": f"refs/changes/65/3965/{current_revision_number}",
            "uploader": {
                "_account_id": uploader_id,
                "email": uploader_email,
            },
            "commit": {"message": message},
        }
        if submit_requirements is None:
            submit_requirements = [
                {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                {"status": "SATISFIED", "name": "Review-Enforcement"},
            ]
        if messages is None:
            messages = [
                {"_revision_number": n} for n in range(1, current_revision_number + 1)
            ]
        return {
            "id": "fuchsia~3965",
            "change_id": dest_cid,
            "owner": {"_account_id": 3873},
            "branch": "main",
            "project": "fuchsia",
            "_number": 3965,
            "status": status,
            "current_revision": current_revision,
            "current_revision_number": current_revision_number,
            "revisions": revisions,
            "labels": labels,
            "submit_requirements": submit_requirements,
            "messages": messages,
        }

    def source_change_dict(
        *,
        status: str = "NEW",
        auto_submit: bool = True,
        current_revision: str = source_rev,
        submit_requirements: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        message = (
            "Update luci-go source\n\n"
            "Bug: 123456\n"
            f"Depends-on: fuchsia:{dest_cid}\n"
            f"Change-Id: {source_cid}\n"
        )
        if submit_requirements is None:
            submit_requirements = [
                {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                {"status": "SATISFIED", "name": "Code-Review"},
            ]
        return {
            "id": "third_party%2Fluci-go~13532",
            "change_id": source_cid,
            "owner": {"_account_id": 3873},
            "branch": "main",
            "project": "third_party/luci-go",
            "_number": 13532,
            "status": status,
            "current_revision": current_revision,
            "current_revision_number": 2,
            "revisions": {
                current_revision: {
                    "_number": 2,
                    "kind": "REWORK",
                    "ref": "refs/changes/32/13532/2",
                    "commit": {"message": message},
                }
            },
            "labels": {
                "Fuchsia-Auto-Submit": (
                    {"approved": {"_account_id": 3873}} if auto_submit else {}
                ),
            },
            "submit_requirements": submit_requirements,
            "messages": [{"_revision_number": 1}, {"_revision_number": 2}],
        }

    def source_dest_base_data(
        *,
        dest_status: str = "NEW",
        source_status: str = "NEW",
        dest_auto_submit: bool = True,
        source_auto_submit: bool = True,
        dest_mega_cq: bool = False,
        uploader_id: int = 3873,
        uploader_email: str = "author@google.com",
        current_revision: str = dest_rev,
        current_revision_number: int = 2,
        revision_kind: str = "REWORK",
        extra_revisions: dict[str, Any] | None = None,
        dest_submit_requirements: list[dict[str, Any]] | None = None,
        source_submit_requirements: list[dict[str, Any]] | None = None,
        dest_messages: list[dict[str, Any]] | None = None,
        extra_footers: str = "",
        trailing_text: str = "",
        include_dest_details: bool = True,
        include_cv: bool = True,
        dest_cv_patchset: int = 2,
        dest_cv_mode: str = "DRY_RUN",
        source_cv_mode: str = "DRY_RUN",
        dest_cv_extra_leading_runs: Iterable[run_pb.Run] = (),
        dest_cv_tryjob_create_time: datetime.datetime = DEFAULT_TRYJOB_CREATE_TIME,
        dest_cv_disable_reuse: bool = False,
        include_tree: bool = True,
        tree_state: str = "OPEN",
        include_pin_read: bool = False,
        manifest_old_rev: str = old_pin_rev,
        include_submodule: bool = False,
        include_takeover_submodule: bool = True,
        element_type: str = "project",
        update_submodule: bool = True,
        send_comment: bool = True,
        dry_run: bool = False,
        repeat_duration_seconds: int = 0,
    ) -> recipe_test_api.TestData:
        d_dict = dest_change_dict(
            status=dest_status,
            auto_submit=dest_auto_submit,
            mega_cq=dest_mega_cq,
            uploader_id=uploader_id,
            uploader_email=uploader_email,
            current_revision=current_revision,
            current_revision_number=current_revision_number,
            revision_kind=revision_kind,
            extra_revisions=extra_revisions,
            submit_requirements=dest_submit_requirements,
            messages=dest_messages,
            extra_footers=extra_footers,
            trailing_text=trailing_text,
        )
        s_dict = source_change_dict(
            status=source_status,
            auto_submit=source_auto_submit,
            submit_requirements=source_submit_requirements,
        )
        data = api.buildbucket.raw_swarming_build_message(
            task_service_account=bot_account,
        ) + source_dest_options(
            element_type=element_type,
            update_submodule=update_submodule,
            send_comment=send_comment,
            dry_run=dry_run,
            repeat_duration_seconds=repeat_duration_seconds,
        )
        iterations = [0, 1] if repeat_duration_seconds else [None]
        for iteration in iterations:
            iter_prefix = f"{iteration}." if iteration is not None else ""
            d_prefix = f"{iter_prefix}{dest_prefix}"
            tree_nest = f"{d_prefix}.check tree status for fuchsia/3965"
            data += api.step_data(
                f"{iter_prefix}fuchsia.get changes", api.json.output([d_dict])
            ) + api.step_data(
                f"{d_prefix}.get dependency status for fuchsia:{source_cid}",
                api.json.output([s_dict]),
            )
            if include_dest_details:
                data += api.step_data(
                    f"{d_prefix}.fetch dest change details",
                    api.json.output(d_dict),
                )
            if include_cv:
                # `gerrit_auto_submit` caches tryjob builds in memory across
                # polling iterations, so Buildbucket is only queried once.
                expect_tryjob_lookup = iteration in (None, 0)
                data += fetch_cv_run_test_data(
                    "fuchsia",
                    "3965",
                    "fuchsia~3965",
                    patchset=dest_cv_patchset,
                    mode=dest_cv_mode,
                    extra_leading_runs=dest_cv_extra_leading_runs,
                    tryjob_create_time=dest_cv_tryjob_create_time,
                    tryjob_disable_reuse=dest_cv_disable_reuse,
                    expect_tryjob_lookup=expect_tryjob_lookup,
                    force_tryjob_lookup=dest_cv_disable_reuse,
                    iteration=iteration,
                )
                if source_status != "MERGED":
                    data += fetch_cv_run_test_data(
                        "fuchsia",
                        "13532",
                        "fuchsia~3965",
                        mode=source_cv_mode,
                        expect_tryjob_lookup=expect_tryjob_lookup,
                        iteration=iteration,
                    )
            if include_tree:
                if iteration in (None, 0):
                    data += api.luci_config.mock_config(
                        "turquoise",
                        "commit-queue.cfg",
                        mock_cq_cfg,
                        nesting=tree_nest,
                    )
                data += api.tree_status.get(
                    prefix=tree_nest,
                    state=tree_state,
                )
        submodule_list_output = (
            "submodule.third_party/luci-go.path=third_party/luci-go\n"
            "submodule.third_party/luci-go.url="
            "https://fuchsia.googlesource.com/third_party/luci-go\n"
            "submodule.third_party/luci-go-other.path=third_party/luci-go-other\n"
            "submodule.third_party/luci-go-other.url="
            "https://fuchsia.googlesource.com/third_party/luci-go\n"
        )
        if include_pin_read or include_submodule:
            manifest_element: dict[str, Any] = {
                "name": "third_party/luci-go",
                "remote": "https://fuchsia.googlesource.com/third_party/luci-go",
            }
            if manifest_old_rev:
                manifest_element["revision"] = manifest_old_rev
            if element_type == "project":
                manifest_element["path"] = "third_party/luci-go"
            data += api.jiri.read_manifest_element(
                "third_party/luci-go",
                manifest_element,
                step_name=f"{dest_prefix}.checkout dest change.read manifest element",
            )
            if update_submodule:
                data += api.git.list_submodules(
                    f"{dest_prefix}.checkout dest change.list submodules",
                    submodule_list_output,
                )
            if (
                include_takeover_submodule
                and source_status != "MERGED"
                and uploader_email != bot_account
                and update_submodule
            ):
                data += api.git.list_submodules(
                    f"{dest_prefix}.take over dest change.list submodules",
                    submodule_list_output,
                )
        if include_submodule:
            # Include two submodules sharing the same remote URL to verify
            # `submodule_path` from the manifest disambiguates them.
            data += api.git.list_submodules(
                f"{dest_prefix}.update dest pin.list submodules",
                submodule_list_output,
            )
        return data

    def check_commit_message(
        check: Any,
        steps: dict[str, Any],
        step_name: str,
        *,
        expect_rolled: bool,
        expected_old_rev: str = old_pin_rev,
        expected_new_rev: str = source_rev,
    ) -> None:
        cmd = steps[step_name].cmd
        msg = cmd[cmd.index("-m") + 1]
        if expect_rolled:
            check(
                "Rolled-Repo: https://fuchsia.googlesource.com/third_party/luci-go\n"
                f"Rolled-Commits: {expected_old_rev[:14]}..{expected_new_rev[:14]}\n"
                f"Change-Id: {dest_cid}" in msg
            )
            check(
                msg.count(
                    "Rolled-Repo: https://fuchsia.googlesource.com/third_party/luci-go"
                )
                == 1
            )
        else:
            check("Rolled-Repo:" not in msg)

    yield (
        api.test("source_dest_atomic_happy_path")
        + source_dest_base_data(
            include_submodule=True,
            # Trailing whitespace-only paragraph must not split Rolled-* footers
            # into a separate paragraph after Change-Id.
            trailing_text="\n   \n",
        )
        + api.step_data(
            f"{dest_prefix}.fetch merged source change",
            api.json.output(
                source_change_dict(status="MERGED", current_revision=merged_source_rev)
            ),
        )
        # Explicitly return `takeover-{dest_rev}` (not default `dest_rev`) so
        # `expected_dest_rev=takeover_sha` is genuinely exercised.
        + api.step_data(
            f"{dest_prefix}.update dest pin.verify dest unchanged before pin push",
            api.json.output(dest_change_dict(current_revision=f"takeover-{dest_rev}")),
        )
        + api.post_process(
            post_process.MustRun,
            source_tree_nest,
            f"{dest_prefix}.fetch source change details",
            f"{dest_prefix}.checkout dest change.jiri init",
            f"{dest_prefix}.checkout dest change.checkout",
            f"{dest_prefix}.checkout dest change.get rebased dest commit message",
            f"{dest_prefix}.checkout dest change.checkout dest branch base",
            f"{dest_prefix}.checkout dest change.read manifest element",
            f"{dest_prefix}.checkout dest change.restore rebased dest",
            f"{dest_prefix}.checkout dest change.list submodules",
            f"{dest_prefix}.take over dest change.jiri edit",
            f"{dest_prefix}.take over dest change.list submodules",
            f"{dest_prefix}.take over dest change.update submodule revision",
            f"{dest_prefix}.take over dest change.git add",
            f"{dest_prefix}.take over dest change.git commit",
            f"{dest_prefix}.take over dest change.verify dest unchanged before takeover",
            f"{dest_prefix}.take over dest change.git push",
            f"{dest_prefix}.take over dest change.fetch dest details after takeover",
            f"{dest_prefix}.verify source unchanged before source submit",
            f"{dest_prefix}.set Dependencies-Satisfied +1",
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.fetch merged source change",
            f"{dest_prefix}.check source commit ahead of pin",
            f"{dest_prefix}.update dest pin.jiri edit",
            f"{dest_prefix}.update dest pin.list submodules",
            f"{dest_prefix}.update dest pin.update submodule revision",
            f"{dest_prefix}.update dest pin.git add",
            f"{dest_prefix}.update dest pin.git commit",
            f"{dest_prefix}.update dest pin.verify dest unchanged before pin push",
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.remove pin checkout",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(
            query_options_contain,
            f"{dest_prefix}.fetch dest change details",
            "ALL_REVISIONS",
        )
        + api.post_process(
            query_options_contain,
            f"{dest_prefix}.fetch dest change details",
            "ALL_COMMITS",
        )
        + api.post_process(
            query_options_contain,
            f"{dest_prefix}.fetch dest change details",
            "DETAILED_ACCOUNTS",
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"{dest_prefix}.take over dest change.jiri edit",
            [
                "-project",
                f"third_party/luci-go={takeover_placeholder_rev}",
                "manifests/third_party/all",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"{dest_prefix}.take over dest change.update submodule revision",
            [
                "update-index",
                "--cacheinfo",
                f"160000,{takeover_placeholder_rev},third_party/luci-go",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"{dest_prefix}.take over dest change.git commit",
            ["--amend", "--allow-empty", "--no-verify"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"{dest_prefix}.take over dest change.git push",
            ["--push-option", "nokeycheck", "origin", "HEAD:refs/for/main%notify=NONE"],
        )
        + api.post_process(
            set_review_for_change,
            f"{dest_prefix}.set Dependencies-Satisfied +1",
            "third_party/luci-go~13532",
            labels={"Dependencies-Satisfied": 1},
            revision_id=source_rev,
        )
        + api.post_process(
            submit_for_change,
            f"{dest_prefix}.submit source change",
            "third_party/luci-go~13532",
        )
        + api.post_process(
            submit_for_change,
            f"{dest_prefix}.submit dest change",
            "fuchsia~3965",
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"{dest_prefix}.update dest pin.jiri edit",
            [
                "-project",
                f"third_party/luci-go={merged_source_rev}",
                "manifests/third_party/all",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"{dest_prefix}.update dest pin.update submodule revision",
            [
                "update-index",
                "--cacheinfo",
                f"160000,{merged_source_rev},third_party/luci-go",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"{dest_prefix}.update dest pin.git add",
            ["--", "manifests/third_party/all"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"{dest_prefix}.update dest pin.git commit",
            ["--amend", "--allow-empty", "--no-verify"],
        )
        + api.post_process(
            check_commit_message,
            f"{dest_prefix}.update dest pin.git commit",
            expect_rolled=True,
            expected_new_rev=merged_source_rev,
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"{dest_prefix}.update dest pin.git push",
            [
                "--push-option",
                "nokeycheck",
                "origin",
                "HEAD:refs/for/main%l=Dependencies-Satisfied+1,notify=NONE",
            ],
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_dry_run")
        + source_dest_base_data(dry_run=True)
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.dry run, skipping source-dest atomic submission",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.checkout dest change",
            f"{dest_prefix}.take over dest change",
            f"{dest_prefix}.set Dependencies-Satisfied +1",
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.update dest pin",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Also exercises tryjob disable_reuse=True (source-dest submits directly
    # without handing off to CQ+2, so disable_reuse must not pause submission).
    yield (
        api.test("source_dest_atomic_import_source_already_merged")
        + source_dest_base_data(
            source_status="MERGED",
            element_type="import",
            update_submodule=False,
            send_comment=False,
            dest_cv_disable_reuse=True,
            include_tree=False,
            include_pin_read=True,
        )
        + api.luci_config.mock_config(
            "turquoise",
            "commit-queue.cfg",
            mock_cq_cfg,
            nesting=dest_tree_nest,
        )
        # Match a real CQ config group without a tree_status verifier (`None`).
        + api.step_data(
            f"{dest_tree_nest}.match-config",
            api.raw_io.stream_output_text("  Matched: no-tree-group\n"),
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_tree_nest}.get current tree status",
            f"{dest_prefix}.send tryjob reuse disabled comment",
            f"{dest_prefix}.take over dest change",
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.fetch merged source change",
            f"{dest_prefix}.update dest pin.update submodule revision",
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"{dest_prefix}.update dest pin.jiri edit",
            [
                "-import",
                f"third_party/luci-go={source_rev}",
                "manifests/third_party/all",
            ],
        )
        + api.post_process(
            check_commit_message,
            f"{dest_prefix}.update dest pin.git commit",
            expect_rolled=False,
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Intermediate commits between old_rev and source_merged_sha were not tested
    # by CV: upload the pin with DS+1 and hand off to auto-submit/CQ rather than
    # directly submitting untested source commits.
    yield (
        api.test("source_dest_atomic_intermediate_source_commits_hand_off")
        + source_dest_base_data(include_submodule=True)
        + api.gitiles.log(
            f"{dest_prefix}.check source commit ahead of pin",
            "intermediate",
            n=2,
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.mark dest pin handed off to CQ",
            f"{dest_prefix}.intermediate source commits found, handing off to CQ",
        )
        + api.post_process(
            set_review_for_change,
            f"{dest_prefix}.mark dest pin handed off to CQ",
            "fuchsia~3965",
            revision_id=f"pin-{source_rev[:8]}",
            tag=DEST_PIN_HANDED_OFF_TAG,
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"{dest_prefix}.update dest pin.git push",
            [
                "--push-option",
                "nokeycheck",
                "origin",
                "HEAD:refs/for/main%l=Dependencies-Satisfied+1,notify=NONE",
            ],
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_takeover_unsatisfied_review_enforcement")
        + source_dest_base_data(include_pin_read=True)
        + api.step_data(
            f"{dest_prefix}.take over dest change.fetch dest details after takeover",
            api.json.output(
                dest_change_dict(
                    uploader_id=1003,
                    uploader_email=bot_account,
                    current_revision=takeover_rev,
                    current_revision_number=3,
                    revision_kind="REWORK",
                    submit_requirements=[
                        {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                        {"status": "UNSATISFIED", "name": "Review-Enforcement"},
                    ],
                )
            ),
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.take over dest change.send dest submit requirements comment",
            DEST_SUBMIT_REQUIREMENTS_TAG,
            "Submission is blocked by unsatisfied submit requirements: "
            "Review-Enforcement.\n\n"
            "Review-Enforcement requires at least two distinct human "
            "Code-Review >= +1 votes (including a +2) now that "
            "cl-deps-checker is the patchset uploader.\n\n"
            "Once the blocking requirements are satisfied, atomic "
            "submission will resume automatically.",
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "dest CL blocked by submit requirements: Review-Enforcement",
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.remove pin checkout",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.update dest pin",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Re-taking over after a human rebase (a different dest revision) must use
    # a distinct placeholder pin so the new takeover patchset still modifies
    # the manifest/submodule and Gerrit classifies it as REWORK.
    rebased_dest_rev = "9999888877776666555544443333222211110000"
    rebased_placeholder_rev = _takeover_placeholder_rev(rebased_dest_rev, source_rev)
    assert rebased_placeholder_rev != takeover_placeholder_rev
    yield (
        api.test("source_dest_atomic_takeover_rebased_uses_distinct_placeholder")
        + source_dest_base_data(
            current_revision=rebased_dest_rev,
            include_submodule=True,
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"{dest_prefix}.take over dest change.jiri edit",
            [
                "-project",
                f"third_party/luci-go={rebased_placeholder_rev}",
                "manifests/third_party/all",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"{dest_prefix}.take over dest change.update submodule revision",
            [
                "update-index",
                "--cacheinfo",
                f"160000,{rebased_placeholder_rev},third_party/luci-go",
            ],
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Non-Review-Enforcement failures (including ERROR/TIMEOUT statuses) fail
    # closed and post the blocking requirement name without the RE hint.
    yield (
        api.test("source_dest_atomic_takeover_other_sr_error")
        + source_dest_base_data(include_pin_read=True)
        + api.step_data(
            f"{dest_prefix}.take over dest change.fetch dest details after takeover",
            api.json.output(
                dest_change_dict(
                    uploader_id=1003,
                    uploader_email=bot_account,
                    current_revision=takeover_rev,
                    current_revision_number=3,
                    revision_kind="REWORK",
                    submit_requirements=[
                        {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                        {"status": "ERROR", "name": "Code-Owners"},
                    ],
                )
            ),
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.take over dest change.send dest submit requirements comment",
            DEST_SUBMIT_REQUIREMENTS_TAG,
            "Submission is blocked by unsatisfied submit requirements: Code-Owners.",
            absent_text="Review-Enforcement",
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "dest CL blocked by submit requirements: Code-Owners",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_takeover_push_fails")
        + source_dest_base_data(include_pin_read=True)
        + api.step_data(f"{dest_prefix}.take over dest change.git push", retcode=1)
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "failed to take over fuchsia-review.googlesource.com/3965",
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.remove pin checkout",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_takeover_fetch_fails")
        + source_dest_base_data(include_pin_read=True)
        + api.step_data(
            f"{dest_prefix}.take over dest change.fetch dest details after takeover",
            retcode=1,
        )
        + api.step_data(
            f"{dest_prefix}.take over dest change.fetch dest details after takeover (2)",
            retcode=1,
        )
        + api.step_data(
            f"{dest_prefix}.take over dest change.fetch dest details after takeover (3)",
            retcode=1,
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "failed to fetch details for fuchsia-review.googlesource.com/3965",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_takeover_not_visible")
        + source_dest_base_data(include_pin_read=True)
        # Simulates replication lag still returning the pre-takeover revision
        # across all 3 post-takeover polling attempts.
        + api.step_data(
            f"{dest_prefix}.take over dest change.fetch dest details after takeover",
            api.json.output(dest_change_dict()),
        )
        + api.step_data(
            f"{dest_prefix}.take over dest change.fetch dest details after takeover (2)",
            api.json.output(dest_change_dict()),
        )
        + api.step_data(
            f"{dest_prefix}.take over dest change.fetch dest details after takeover (3)",
            api.json.output(dest_change_dict()),
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "takeover patchset not yet visible; retrying",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_takeover_missing_submit_requirements")
        + source_dest_base_data(include_pin_read=True)
        + api.step_data(
            f"{dest_prefix}.take over dest change.fetch dest details after takeover",
            api.json.output(
                dest_change_dict(
                    uploader_id=1003,
                    uploader_email=bot_account,
                    current_revision=takeover_rev,
                    current_revision_number=3,
                    revision_kind="REWORK",
                    submit_requirements=[],
                )
            ),
        )
        + api.step_data(
            f"{dest_prefix}.take over dest change.fetch dest details after takeover (2)",
            api.json.output(
                dest_change_dict(
                    uploader_id=1003,
                    uploader_email=bot_account,
                    current_revision=takeover_rev,
                    current_revision_number=3,
                    revision_kind="REWORK",
                    submit_requirements=[],
                )
            ),
        )
        + api.step_data(
            f"{dest_prefix}.take over dest change.fetch dest details after takeover (3)",
            api.json.output(
                dest_change_dict(
                    uploader_id=1003,
                    uploader_email=bot_account,
                    current_revision=takeover_rev,
                    current_revision_number=3,
                    revision_kind="REWORK",
                    submit_requirements=[],
                )
            ),
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "pending submit requirements",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.take over dest change.send dest submit requirements comment",
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Post-takeover replication lag recovers on a retry attempt and proceeds.
    yield (
        api.test("source_dest_atomic_takeover_lag_recovers_on_retry")
        + source_dest_base_data(include_submodule=True)
        + api.step_data(
            f"{dest_prefix}.take over dest change.fetch dest details after takeover",
            api.json.output(dest_change_dict()),
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.take over dest change.fetch dest details after takeover (2)",
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # If Gerrit classifies the takeover patchset as non-`REWORK`, abort before
    # touching the source.
    non_rework_takeover_dict = dest_change_dict(
        uploader_id=1003,
        uploader_email=bot_account,
        current_revision=takeover_rev,
        current_revision_number=3,
    )
    non_rework_takeover_dict["revisions"][takeover_rev]["kind"] = "NO_CHANGE"
    yield (
        api.test("source_dest_atomic_takeover_non_rework_aborts")
        + source_dest_base_data(include_pin_read=True)
        + api.step_data(
            f"{dest_prefix}.take over dest change.fetch dest details after takeover",
            api.json.output(non_rework_takeover_dict),
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "takeover patchset was not REWORK; aborting",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Post-takeover WIP/abandoned, concurrent upload, or lost Auto-Submit must
    # abort immediately without retrying, commenting, or submitting source.
    unsatisfied_re_srs = [
        {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
        {"status": "UNSATISFIED", "name": "Review-Enforcement"},
    ]
    for case_name, dict_kwargs, extra_fields, expected_text in [
        (
            "wip",
            {
                "current_revision": takeover_rev,
                "submit_requirements": unsatisfied_re_srs,
            },
            {"work_in_progress": True},
            "dest change updated during takeover; retrying",
        ),
        (
            "concurrent_upload",
            {
                "current_revision": "concurrent-third-rev",
                "submit_requirements": unsatisfied_re_srs,
            },
            {},
            "dest change updated during takeover; retrying",
        ),
        (
            "lost_auto_submit",
            {
                "current_revision": takeover_rev,
                "auto_submit": False,
                "submit_requirements": unsatisfied_re_srs,
            },
            {},
            "dest change no longer ready; retrying",
        ),
    ]:
        yield (
            api.test(f"source_dest_atomic_post_takeover_{case_name}")
            + source_dest_base_data(include_pin_read=True)
            + api.step_data(
                f"{dest_prefix}.take over dest change.fetch dest details after takeover",
                api.json.output(
                    {
                        **dest_change_dict(**dict_kwargs),
                        **extra_fields,
                    }
                ),
            )
            + api.post_process(
                post_process.StepTextEquals,
                dest_prefix,
                expected_text,
            )
            + api.post_process(
                post_process.DoesNotRun,
                f"{dest_prefix}.take over dest change.fetch dest details after takeover (2)",
                f"{dest_prefix}.take over dest change.send dest submit requirements comment",
                f"{dest_prefix}.submit source change",
            )
            + api.post_process(post_process.StatusSuccess)
            + api.post_process(post_process.DropExpectation)
        )

    # If `attempt_conflict_resolution` auto-rebased `dest` during mergeability
    # checks, bail immediately rather than reusing stale `dest_change`.
    yield (
        api.test("source_dest_atomic_dest_rebased_during_mergeability")
        + source_dest_base_data(include_cv=False, include_tree=False)
        + api.step_data(
            f"{dest_prefix}.verify dest unchanged after mergeability",
            api.json.output(dest_change_dict(current_revision="rebased-dest-rev")),
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "dest change updated during check; retrying",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.checkout dest change",
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Pre-pin-push verification retries when a lagging replica still reports
    # the pre-takeover revision right after `takeover_sha` was pushed.
    yield (
        api.test("source_dest_atomic_pin_push_retries_takeover_lag")
        + source_dest_base_data(include_submodule=True)
        + api.step_data(
            f"{dest_prefix}.update dest pin.verify dest unchanged before pin push",
            api.json.output(dest_change_dict(current_revision=dest_rev)),
        )
        + api.step_data(
            f"{dest_prefix}.update dest pin.verify dest unchanged before pin push (2)",
            api.json.output(dest_change_dict(current_revision=f"takeover-{dest_rev}")),
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.update dest pin.verify dest unchanged before pin push (2)",
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    def takeover_dest_extra_revisions(
        ps2_depends_on: str = f"fuchsia:{source_cid}",
    ) -> dict[str, Any]:
        return {
            dest_rev: {
                "_number": 2,
                "kind": "REWORK",
                "ref": "refs/changes/65/3965/2",
                "uploader": {"_account_id": 3873, "email": "author@google.com"},
                "commit": {
                    "message": (
                        "Update dest feature\n\n"
                        "Bug: 123456\n"
                        f"Depends-on: {ps2_depends_on}\n"
                        f"Change-Id: {dest_cid}\n"
                    )
                },
            }
        }

    # Resuming from a bot-uploaded REWORK placeholder takeover patchset once
    # Review-Enforcement passes: skips redundant takeover, verifies the passing
    # CV run on the pre-takeover human patchset (PS2), reads old_rev from
    # HEAD~1, and proceeds to submit source -> update pin -> submit.
    yield (
        api.test("source_dest_atomic_resume_takeover_reuses_cv")
        + source_dest_base_data(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            dest_cv_patchset=2,
            include_submodule=True,
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.checkout dest change.checkout dest branch base",
            f"{dest_prefix}.checkout dest change.read manifest element",
            f"{dest_prefix}.checkout dest change.restore rebased dest",
            f"{dest_prefix}.verify dest unchanged before source submit",
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.submit dest change",
        )
        # Verify mergeability and checkout target the pre-takeover PS2 ref
        # (not the placeholder PS3 ref that may conflict with regular rolls).
        + api.post_process(
            check_revision_id,
            f"{dest_prefix}.get mergeable",
            dest_rev,
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"{dest_prefix}.checkout dest change.checkout.git fetch",
            ["refs/changes/65/3965/2"],
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.set CQ +1",
            f"{dest_prefix}.take over dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # If someone votes CQ+1 on the bot placeholder takeover patchset (PS3),
    # that doomed run fails (or is in-flight) and must be ignored when checking
    # the pre-takeover human patchset's (PS2) passing CV run.
    yield (
        api.test("source_dest_atomic_resume_takeover_ignores_placeholder_cq_run")
        + source_dest_base_data(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            dest_cv_patchset=2,
            dest_cv_extra_leading_runs=[
                run_pb.Run(
                    id="projects/prj/runs/99",
                    mode="DRY_RUN",
                    cls=[run_pb.GerritChange(patchset=3)],
                    status=run_pb.Run.FAILED,
                    start_time=timestamp_pb2.Timestamp(seconds=4063228300),
                ),
            ],
            include_submodule=True,
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send takeover CV expired comment",
            f"{dest_prefix}.set CQ +1",
            f"{dest_prefix}.take over dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # If a human clicks Rebase in the Gerrit UI on a bot placeholder takeover
    # patchset (PS3 bot REWORK -> PS4 human TRIVIAL_REBASE), `base_ps` is still
    # the bot's PS3: validate CV against PS2 (ignoring any CQ+1 on PS4), read
    # old_rev from HEAD~1, and re-run takeover since the current uploader is
    # now human so Gerrit checks submit requirements under the bot again.
    yield (
        api.test("source_dest_atomic_resume_takeover_human_ui_rebase")
        + source_dest_base_data(
            uploader_id=3873,
            uploader_email="author@google.com",
            current_revision="rebased-takeover-rev",
            current_revision_number=4,
            revision_kind="TRIVIAL_REBASE",
            extra_revisions={
                **takeover_dest_extra_revisions(),
                takeover_rev: {
                    "_number": 3,
                    "kind": "REWORK",
                    "ref": "refs/changes/65/3965/3",
                    "uploader": {"_account_id": 1003, "email": bot_account},
                    "commit": {
                        "message": (
                            "Update dest feature\n\n"
                            "Bug: 123456\n"
                            f"Depends-on: fuchsia:{source_cid}\n"
                            f"Change-Id: {dest_cid}\n"
                        )
                    },
                },
            },
            dest_cv_patchset=2,
            dest_cv_extra_leading_runs=[
                run_pb.Run(
                    id="projects/prj/runs/100",
                    mode="DRY_RUN",
                    cls=[run_pb.GerritChange(patchset=4)],
                    status=run_pb.Run.RUNNING,
                    start_time=timestamp_pb2.Timestamp(seconds=4063228300),
                ),
            ],
            include_submodule=True,
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.checkout dest change.checkout dest branch base",
            f"{dest_prefix}.checkout dest change.restore rebased dest",
            f"{dest_prefix}.take over dest change.git push",
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send takeover CV expired comment",
            f"{dest_prefix}.set CQ +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Resuming from a bot takeover when dest's pre-takeover CV is fresh but
    # source still needs a CQ dry run.
    yield (
        api.test("source_dest_atomic_resume_takeover_source_cv_pending")
        + source_dest_base_data(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            include_cv=False,
            include_tree=False,
        )
        + fetch_cv_run_test_data(
            "fuchsia", "3965", "fuchsia~3965", patchset=2, mode="DRY_RUN"
        )
        + fetch_cv_run_test_data("fuchsia", "13532", "fuchsia~3965", has_runs=False)
        + api.post_process(
            set_review_for_change,
            f"{dest_prefix}.set CQ +1",
            "third_party/luci-go~13532",
            labels={"Commit-Queue": 1},
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.take over dest change",
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # If the pre-takeover CV run's tryjobs expired (> 24h) while waiting on
    # a placeholder-pin takeover patchset, do NOT trigger CQ+1 on the
    # placeholder pin; advise the author to upload a fresh patchset instead.
    yield (
        api.test("source_dest_atomic_resume_takeover_expired_cv_comments")
        + source_dest_base_data(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            include_cv=False,
            include_tree=False,
        )
        + fetch_cv_run_test_data(
            "fuchsia",
            "3965",
            "fuchsia~3965",
            patchset=2,
            mode="DRY_RUN",
            tryjob_create_time=TEST_NOW - datetime.timedelta(hours=25),
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send takeover CV expired comment",
            DEST_TAKEOVER_CV_EXPIRED_TAG,
            "placeholder manifest pin",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.set CQ +1",
            f"{dest_prefix}.take over dest change",
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Mode-restricted tryjobs on pre-takeover CV must not spam
    # TRYJOB_REUSE_MODE_RESTRICTED_TAG (which would dedup against PS2 while
    # posting on current PS3).
    yield (
        api.test("source_dest_atomic_resume_takeover_mode_restricted_no_spam")
        + source_dest_base_data(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            include_cv=False,
            include_tree=False,
        )
        + fetch_cv_run_test_data(
            "fuchsia",
            "3965",
            "fuchsia~3965",
            patchset=2,
            mode="DRY_RUN",
            allowed_reuse_modes=["DRY_RUN"],
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.send takeover CV expired comment",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send tryjob reuse mode restricted comment",
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Transient Buildbucket tryjob lookup failures on pre-takeover CV retry
    # quietly without falsely posting DEST_TAKEOVER_CV_EXPIRED_TAG.
    yield (
        api.test("source_dest_atomic_resume_takeover_tryjob_lookup_error_retries")
        + source_dest_base_data(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            include_cv=False,
            include_tree=False,
        )
        + fetch_cv_run_test_data(
            "fuchsia",
            "3965",
            "fuchsia~3965",
            patchset=2,
            mode="DRY_RUN",
            tryjob_lookup_error=True,
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send takeover CV expired comment",
            f"{dest_prefix}.set CQ +1",
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Commit-message edits over a takeover patchset (or missing commit message
    # metadata) fail closed without reusing the pre-takeover CV run or
    # triggering CQ+1.
    yield (
        api.test("source_dest_atomic_resume_takeover_commit_msg_changed")
        + source_dest_base_data(
            uploader_id=3873,
            uploader_email="author@google.com",
            current_revision="edited-takeover-rev",
            current_revision_number=4,
            revision_kind="NO_CODE_CHANGE",
            extra_footers="No-Try: true\n",
            extra_revisions={
                **takeover_dest_extra_revisions(),
                takeover_rev: {
                    "_number": 3,
                    "kind": "REWORK",
                    "ref": "refs/changes/65/3965/3",
                    "uploader": {"_account_id": 1003, "email": bot_account},
                    "commit": {
                        "message": (
                            "Update dest feature\n\n"
                            "Bug: 123456\n"
                            f"Depends-on: fuchsia:{source_cid}\n"
                            f"Change-Id: {dest_cid}\n"
                        )
                    },
                },
            },
            include_cv=False,
            include_tree=False,
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.send takeover CV expired comment",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.set CQ +1",
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_resume_takeover_missing_pre_commit_msg")
        + source_dest_base_data(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions={
                dest_rev: {
                    "_number": 2,
                    "kind": "REWORK",
                    "ref": "refs/changes/65/3965/2",
                    "uploader": {"_account_id": 3873, "email": "author@google.com"},
                }
            },
            include_cv=False,
            include_tree=False,
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.send takeover CV expired comment",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Pre-takeover human patchset merge conflict posts MERGE_CONFLICT_TAG on
    # the current patchset; source merge conflict on resume also stops cleanly.
    yield (
        api.test("source_dest_atomic_resume_takeover_pre_takeover_conflict")
        + source_dest_base_data(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(
            f"{dest_prefix}.get mergeable",
            api.json.output({"mergeable": False}),
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send merge conflict comment",
            MERGE_CONFLICT_TAG,
            "Merge conflict detected",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Transient `get mergeable` RPC failures must bail without posting a false
    # merge-conflict comment to the CL owner.
    yield (
        api.test("source_dest_atomic_resume_takeover_mergeable_rpc_fails")
        + source_dest_base_data(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(f"{dest_prefix}.get mergeable", retcode=1)
        + api.step_data(f"{dest_prefix}.get mergeable (2)", retcode=1)
        + api.step_data(f"{dest_prefix}.get mergeable (3)", retcode=1)
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send merge conflict comment",
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Missing uploader.email on walked pre-takeover patchsets fails closed.
    yield (
        api.test("source_dest_atomic_resume_takeover_walkback_missing_uploader")
        + source_dest_base_data(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions={
                dest_rev: {
                    "_number": 2,
                    "kind": "REWORK",
                    "ref": "refs/changes/65/3965/2",
                    "uploader": {"_account_id": 3873},
                    "commit": {
                        "message": (
                            "Update dest feature\n\n"
                            f"Depends-on: fuchsia:{source_cid}\n"
                            f"Change-Id: {dest_cid}\n"
                        )
                    },
                },
            },
            include_cv=False,
            include_tree=False,
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send takeover CV expired comment",
            DEST_TAKEOVER_CV_EXPIRED_TAG,
            "no longer valid/fresh",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_resume_takeover_source_conflict")
        + source_dest_base_data(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(
            f"{dest_prefix}.get mergeable (2)",
            api.json.output({"mergeable": False}),
        )
        + api.step_data(f"{dest_prefix}.rebase", retcode=1)
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send merge conflict comment",
            MERGE_CONFLICT_TAG,
            "Merge conflict detected",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # If all revisions on a bot-uploaded takeover lack a pre-takeover human
    # patchset (e.g. missing revision metadata), fail closed cleanly.
    yield (
        api.test("source_dest_atomic_resume_takeover_no_human_patchset")
        + source_dest_base_data(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=1,
            revision_kind="REWORK",
            include_cv=False,
            include_tree=False,
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.send takeover CV expired comment",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Source manually merged while dest sits on a bot placeholder takeover
    # patchset: must still update the pin before submitting.
    yield (
        api.test("source_dest_atomic_resume_takeover_source_merged")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            dest_cv_patchset=2,
            include_submodule=True,
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.checkout dest change.checkout dest branch base",
            f"{dest_prefix}.update dest pin.jiri edit",
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.take over dest change",
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Source already merged while dest sits on a bot placeholder takeover
    # whose pre-takeover CV is missing or expired (or hits a merge conflict):
    # posts half-landed alert without failing the build.
    yield (
        api.test("source_dest_atomic_half_landed_takeover_cv_missing")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            include_cv=False,
            include_tree=False,
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send dest half-landed comment",
            DEST_HALF_LANDED_TAG,
            "already merged",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_half_landed_takeover_cv_expired")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            include_cv=False,
            include_tree=False,
        )
        + fetch_cv_run_test_data(
            "fuchsia",
            "3965",
            "fuchsia~3965",
            patchset=2,
            mode="DRY_RUN",
            tryjob_create_time=TEST_NOW - datetime.timedelta(hours=25),
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send dest half-landed comment",
            DEST_HALF_LANDED_TAG,
            "already merged",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_half_landed_placeholder_merge_conflict")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(
            f"{dest_prefix}.get mergeable",
            api.json.output({"mergeable": False}),
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send dest half-landed comment",
            DEST_HALF_LANDED_TAG,
            "merge conflict on dest change",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send merge conflict comment",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Resuming a bot pin patchset handed off to CQ (`DEST_PIN_HANDED_OFF_TAG`,
    # even after a trivial rebase/edit cleared DS+1): restores DS+1 pinned to
    # `current_revision` and hands back to CQ without re-amending or
    # direct-submitting.
    yield (
        api.test("source_dest_atomic_resume_handed_off_patchset")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=3873,
            uploader_email="author@google.com",
            current_revision="rebased-cq-pin-rev",
            current_revision_number=4,
            revision_kind="NO_CODE_CHANGE",
            extra_revisions={
                **takeover_dest_extra_revisions(),
                "pin-rev": {
                    "_number": 3,
                    "kind": "REWORK",
                    "ref": "refs/changes/65/3965/3",
                    "uploader": {"_account_id": 1003, "email": bot_account},
                    "commit": {
                        "message": (
                            "Update dest feature\n\n"
                            "Bug: 123456\n"
                            f"Depends-on: fuchsia:{source_cid}\n"
                            f"Change-Id: {dest_cid}\n"
                        )
                    },
                },
            },
            dest_messages=[
                {
                    "_revision_number": 3,
                    "tag": DEST_PIN_HANDED_OFF_TAG,
                    "author": {"email": bot_account},
                },
                {"_revision_number": 4},
            ],
            include_cv=False,
            include_tree=False,
        )
        + api.post_process(
            set_review_for_change,
            f"{dest_prefix}.set Dependencies-Satisfied +1",
            "fuchsia~3965",
            labels={"Dependencies-Satisfied": 1},
            revision_id="rebased-cq-pin-rev",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.fetch turquoise CV status for fuchsia-review.googlesource.com/3965",
            f"{dest_prefix}.checkout dest change",
            f"{dest_prefix}.update dest pin",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # A non-bot commenter spoofing `DEST_PIN_HANDED_OFF_TAG` (directly or via
    # `on_behalf_of` where `author` is the bot but `real_author` is the
    # attacker) on a bot placeholder takeover patchset must NOT skip CV or pin
    # updates.
    for case_name, spoof_msg in [
        (
            "author",
            {
                "_revision_number": 3,
                "tag": DEST_PIN_HANDED_OFF_TAG,
                "author": {"email": "attacker@example.com"},
            },
        ),
        (
            "real_author_impersonation",
            {
                "_revision_number": 3,
                "tag": DEST_PIN_HANDED_OFF_TAG,
                "author": {"email": bot_account},
                "real_author": {"email": "attacker@example.com"},
            },
        ),
    ]:
        yield (
            api.test(f"source_dest_atomic_spoofed_handed_off_tag_{case_name}")
            + source_dest_base_data(
                source_status="MERGED",
                uploader_id=1003,
                uploader_email=bot_account,
                current_revision=takeover_rev,
                current_revision_number=3,
                revision_kind="REWORK",
                extra_revisions=takeover_dest_extra_revisions(),
                dest_messages=[spoof_msg],
                dest_cv_patchset=2,
                include_submodule=True,
            )
            + api.post_process(
                post_process.MustRun,
                f"{dest_prefix}.fetch turquoise CV status for fuchsia-review.googlesource.com/3965",
                f"{dest_prefix}.checkout dest change",
                f"{dest_prefix}.update dest pin.git push",
                f"{dest_prefix}.submit dest change",
            )
            + api.post_process(post_process.StatusSuccess)
            + api.post_process(post_process.DropExpectation)
        )

    # Source already merged and bot-uploaded dest now has unsatisfied submit
    # requirements: post one-time alert comment on dest and record output
    # properties and summary markdown without failing the build.
    yield (
        api.test("source_dest_atomic_half_landed_bot_dest_not_ready")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision="pin-rev",
            current_revision_number=3,
            dest_submit_requirements=[
                {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                {"status": "UNSATISFIED", "name": "Code-Review"},
            ],
            include_dest_details=False,
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(
            f"{dest_prefix}.fetch dest details for half-landed check",
            api.json.output(
                dest_change_dict(
                    uploader_id=1003,
                    uploader_email=bot_account,
                    current_revision="pin-rev",
                    current_revision_number=3,
                    submit_requirements=[
                        {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                        {"status": "UNSATISFIED", "name": "Code-Review"},
                    ],
                )
            ),
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send dest half-landed comment",
            DEST_HALF_LANDED_TAG,
            "unsatisfied submit requirements: Code-Review",
        )
        + api.post_process(
            post_process.PropertyEquals,
            HALF_LANDED_PAIRS_PROPERTY,
            [
                {
                    "dest_url": "https://fuchsia-review.googlesource.com/c/fuchsia/+/3965",
                    "source_url": "https://fuchsia-review.googlesource.com/c/third_party/luci-go/+/13532",
                    "reason": "unsatisfied submit requirements: Code-Review",
                }
            ],
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            "Failed to finish source-dest atomic submission",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Source manually merged while dest is still on a human patchset and not
    # ready: must NOT alert or fail the build.
    yield (
        api.test("source_dest_atomic_source_merged_human_dest_not_ready")
        + source_dest_base_data(
            source_status="MERGED",
            dest_auto_submit=False,
            include_dest_details=False,
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(
            f"{dest_prefix}.fetch dest details for half-landed check",
            api.json.output(dest_change_dict(auto_submit=False)),
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send dest half-landed comment",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_half_landed_bot_dest_merge_conflict")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision="pin-rev",
            current_revision_number=3,
            dest_messages=[
                {
                    "_revision_number": 3,
                    "tag": DEST_PIN_HANDED_OFF_TAG,
                    "author": {"email": bot_account},
                },
            ],
            include_cv=False,
            include_tree=False,
        )
        + mergeable_test_data("fuchsia~3965", False, gerrit_host="fuchsia")
        + api.step_data(f"{dest_prefix}.rebase", retcode=1)
        + api.step_data(
            f"{dest_prefix}.fetch dest details for half-landed check",
            api.json.output(
                dest_change_dict(
                    uploader_id=1003,
                    uploader_email=bot_account,
                    current_revision="pin-rev",
                    current_revision_number=3,
                )
            ),
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send dest half-landed comment",
            DEST_HALF_LANDED_TAG,
            "merge conflict on dest change",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send merge conflict comment",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # `_alert_if_bot_dest_half_landed` must NOT alert or fail the build when
    # NoteDb shows the dest was concurrently merged, abandoned, updated to a
    # new revision, or had a transient detail fetch failure.
    for case_name, detailed_override in [
        (
            "merged",
            dest_change_dict(
                status="MERGED",
                uploader_id=1003,
                uploader_email=bot_account,
                current_revision="pin-rev",
                current_revision_number=3,
            ),
        ),
        (
            "abandoned",
            dest_change_dict(
                status="ABANDONED",
                uploader_id=1003,
                uploader_email=bot_account,
                current_revision="pin-rev",
                current_revision_number=3,
            ),
        ),
        (
            "updated_rev",
            dest_change_dict(
                uploader_id=1003,
                uploader_email=bot_account,
                current_revision="newer-rev",
                current_revision_number=4,
            ),
        ),
    ]:
        yield (
            api.test(f"source_dest_atomic_half_landed_guard_{case_name}")
            + source_dest_base_data(
                source_status="MERGED",
                uploader_id=1003,
                uploader_email=bot_account,
                current_revision="pin-rev",
                current_revision_number=3,
                dest_submit_requirements=[
                    {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                    {"status": "UNSATISFIED", "name": "Code-Review"},
                ],
                include_dest_details=False,
                include_cv=False,
                include_tree=False,
            )
            + api.step_data(
                f"{dest_prefix}.fetch dest details for half-landed check",
                api.json.output(detailed_override),
            )
            + api.post_process(
                post_process.DoesNotRun,
                f"{dest_prefix}.send dest half-landed comment",
            )
            + api.post_process(post_process.StatusSuccess)
            + api.post_process(post_process.DropExpectation)
        )

    yield (
        api.test("source_dest_atomic_half_landed_guard_fetch_fails")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision="pin-rev",
            current_revision_number=3,
            dest_submit_requirements=[
                {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                {"status": "UNSATISFIED", "name": "Code-Review"},
            ],
            include_dest_details=False,
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(
            f"{dest_prefix}.fetch dest details for half-landed check",
            retcode=1,
        )
        + api.step_data(
            f"{dest_prefix}.fetch dest details for half-landed check (2)",
            retcode=1,
        )
        + api.step_data(
            f"{dest_prefix}.fetch dest details for half-landed check (3)",
            retcode=1,
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send dest half-landed comment",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_missing_uploader_identity")
        + source_dest_base_data(
            uploader_email="",
            include_cv=False,
            include_tree=False,
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "uploader identity unavailable; skipping",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.take over dest change",
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # If dest_branch already rolled past the source while the dest is sitting
    # on a bot placeholder-pin takeover patchset, upload the clean rebased
    # pre-takeover commit (without the placeholder pin edit) with DS+1, tag it
    # for CQ handoff, and hand off to CQ instead of wedging or failing.
    yield (
        api.test("source_dest_atomic_bot_takeover_already_pinned_hands_off")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            dest_cv_patchset=2,
            include_pin_read=True,
            manifest_old_rev=source_rev,
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.update dest pin.git commit",
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.mark dest pin handed off to CQ",
            f"{dest_prefix}.pin already up to date; uploaded clean dest for CQ",
        )
        + api.post_process(
            check_commit_message,
            f"{dest_prefix}.update dest pin.git commit",
            expect_rolled=False,
        )
        + api.post_process(
            set_review_for_change,
            f"{dest_prefix}.mark dest pin handed off to CQ",
            "fuchsia~3965",
            revision_id="pin-clean",
            tag=DEST_PIN_HANDED_OFF_TAG,
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.mark dest pin handed off to CQ",
            DEST_PIN_HANDED_OFF_TAG,
            "Manifest pin is already up to date; uploaded clean patchset",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.update dest pin.jiri edit",
            f"{dest_prefix}.set Dependencies-Satisfied +1",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_bot_takeover_already_pinned_upload_fails")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            dest_cv_patchset=2,
            include_pin_read=True,
            manifest_old_rev=source_rev,
        )
        + api.step_data(f"{dest_prefix}.update dest pin.git push", retcode=1)
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send dest half-landed comment",
            DEST_HALF_LANDED_TAG,
            "failed to update pin on fuchsia-review.googlesource.com/3965",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_dest_already_merged")
        + source_dest_options()
        + api.step_data(
            "fuchsia.get changes",
            api.json.output([source_change_dict(status="NEW")]),
        )
        + api.step_data(
            f"fuchsia.change third_party/luci-go~13532.get dependency status for fuchsia:{dest_cid}",
            api.json.output([dest_change_dict(status="MERGED")]),
        )
        + api.post_process(
            set_review_for_change,
            "fuchsia.change third_party/luci-go~13532.set Dependencies-Satisfied +1",
            "third_party/luci-go~13532",
            labels={"Dependencies-Satisfied": 1},
        )
        + api.post_process(
            post_process.DoesNotRun,
            "fuchsia.change third_party/luci-go~13532.fetch dest change details",
            "fuchsia.change third_party/luci-go~13532.submit source change",
            "fuchsia.change third_party/luci-go~13532.update dest pin",
            "fuchsia.change third_party/luci-go~13532.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_abandoned_partner")
        + source_dest_base_data(
            source_status="ABANDONED",
            include_dest_details=False,
            include_cv=False,
            include_tree=False,
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "paired change abandoned",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_not_ready")
        + source_dest_base_data(
            source_auto_submit=False,
            include_dest_details=False,
            include_cv=False,
            include_tree=False,
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.send auto-submit comments",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.fetch dest change details",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_merge_conflict")
        + source_dest_base_data(
            include_dest_details=False,
            include_cv=False,
            include_tree=False,
        )
        + mergeable_test_data("fuchsia~3965", False, gerrit_host="fuchsia")
        + api.step_data(f"{dest_prefix}.rebase", retcode=1)
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.send merge conflict comment",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_fetch_details_fails")
        + source_dest_base_data(
            include_dest_details=False,
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(f"{dest_prefix}.fetch dest change details", retcode=1)
        + api.step_data(f"{dest_prefix}.fetch dest change details (2)", retcode=1)
        + api.step_data(f"{dest_prefix}.fetch dest change details (3)", retcode=1)
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "failed to fetch details for fuchsia-review.googlesource.com/3965",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_dest_changed_during_check")
        + source_dest_base_data(
            include_dest_details=False,
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(
            f"{dest_prefix}.fetch dest change details",
            api.json.output(
                dest_change_dict(
                    current_revision="9999999999999999999999999999999999999999"
                )
            ),
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "dest change updated during check; retrying",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_cv_pending")
        + source_dest_base_data(include_cv=False, include_tree=False)
        + fetch_cv_run_test_data("fuchsia", "3965", "fuchsia~3965", mode="DRY_RUN")
        + fetch_cv_run_test_data("fuchsia", "13532", "fuchsia~3965", has_runs=False)
        + api.post_process(
            set_review_for_change,
            f"{dest_prefix}.set CQ +1",
            "third_party/luci-go~13532",
            labels={"Commit-Queue": 1},
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Runs two polling iterations to verify the CQ config cache avoids
    # re-running `match-config` on iteration 1 while tree status still
    # refreshes each iteration.
    yield (
        api.test("source_dest_atomic_tree_closed")
        + source_dest_base_data(tree_state="CLOSED", repeat_duration_seconds=20)
        + api.post_process(
            post_process.MustRun,
            f"0.{dest_tree_nest}.match-config",
            f"0.{dest_tree_nest}.get current tree status",
            f"1.{dest_tree_nest}.get current tree status",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"1.{dest_tree_nest}.match-config",
            f"0.{dest_prefix}.submit source change",
            f"1.{dest_prefix}.submit source change",
        )
        + api.post_process(
            post_process.StepTextEquals,
            f"0.{dest_prefix}",
            "tree for fuchsia is closed",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Runs two iterations to verify `cache_unmatched=False` retries failed
    # `match-config` lookups instead of permanently caching the failure.
    yield (
        api.test("source_dest_atomic_no_cq_config_group")
        + source_dest_base_data(include_tree=False, repeat_duration_seconds=20)
        + api.luci_config.mock_config(
            "turquoise",
            "commit-queue.cfg",
            mock_cq_cfg,
            nesting=f"0.{dest_tree_nest}",
        )
        + api.step_data(f"0.{dest_tree_nest}.match-config", retcode=1)
        + api.step_data(f"1.{dest_tree_nest}.match-config", retcode=1)
        + api.post_process(
            post_process.MustRun,
            f"0.{dest_tree_nest}.match-config",
            f"1.{dest_tree_nest}.match-config",
        )
        + api.post_process(
            post_process.StepTextEquals,
            f"0.{dest_prefix}",
            "no CQ config group matched for fuchsia-review.googlesource.com/3965",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"0.{dest_prefix}.submit source change",
            f"1.{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_checkout_fails")
        + source_dest_base_data()
        + api.step_data(
            f"{dest_prefix}.checkout dest change.jiri init",
            retcode=1,
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "failed to check out fuchsia-review.googlesource.com/3965",
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.remove pin checkout",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send dest half-landed comment",
            f"{dest_prefix}.take over dest change",
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_half_landed_checkout_fails")
        + source_dest_base_data(source_status="MERGED")
        + api.step_data(
            f"{dest_prefix}.checkout dest change.jiri init",
            retcode=1,
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send dest half-landed comment",
            DEST_HALF_LANDED_TAG,
            "failed to check out fuchsia-review.googlesource.com/3965",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_source_submit_fails")
        + source_dest_base_data(include_pin_read=True)
        + api.step_data(f"{dest_prefix}.submit source change", retcode=1)
        + api.post_process(
            set_review_for_change,
            f"{dest_prefix}.unset Dependencies-Satisfied",
            "third_party/luci-go~13532",
            labels={"Dependencies-Satisfied": 0},
            revision_id=source_rev,
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "failed to submit fuchsia-review.googlesource.com/13532",
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.remove pin checkout",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.update dest pin",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_unset_ds_fails", status="INFRA_FAILURE")
        + source_dest_base_data(include_pin_read=True)
        + api.step_data(f"{dest_prefix}.submit source change", retcode=1)
        + api.step_data(f"{dest_prefix}.unset Dependencies-Satisfied", retcode=1)
        + api.step_data(f"{dest_prefix}.unset Dependencies-Satisfied (2)", retcode=1)
        + api.step_data(f"{dest_prefix}.unset Dependencies-Satisfied (3)", retcode=1)
        + api.post_process(post_process.StatusException)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_source_merge_not_visible")
        + source_dest_base_data(include_pin_read=True)
        + api.step_data(
            f"{dest_prefix}.fetch merged source change",
            api.json.output(source_change_dict(status="NEW")),
        )
        + api.step_data(
            f"{dest_prefix}.fetch merged source change (2)",
            api.json.output(source_change_dict(status="NEW")),
        )
        + api.step_data(
            f"{dest_prefix}.fetch merged source change (3)",
            api.json.output(source_change_dict(status="NEW")),
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send dest half-landed comment",
            DEST_HALF_LANDED_TAG,
            "source change merge not yet visible",
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "source change merge not yet visible",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.update dest pin",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Brief replication lag delaying MERGED after source submit recovers via
    # short retry instead of leaving the pair half-landed.
    yield (
        api.test("source_dest_atomic_source_merge_visible_after_retry")
        + source_dest_base_data(include_submodule=True)
        + api.step_data(
            f"{dest_prefix}.fetch merged source change",
            api.json.output(source_change_dict(status="NEW")),
        )
        + api.step_data(
            f"{dest_prefix}.fetch merged source change (2)",
            api.json.output(
                source_change_dict(
                    status="MERGED", current_revision="source-landed-sha-999999"
                )
            ),
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.fetch merged source change (2)",
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    for case_name, source_status in [
        ("source_merged", "MERGED"),
        ("after_source_submit", "NEW"),
    ]:
        yield (
            api.test(f"source_dest_atomic_pin_history_fails_{case_name}")
            + source_dest_base_data(
                source_status=source_status,
                include_pin_read=True,
            )
            + api.step_data(
                f"{dest_prefix}.check source commit ahead of pin", retcode=1
            )
            + api.step_data(
                f"{dest_prefix}.check source commit ahead of pin (2)", retcode=1
            )
            + api.step_data(
                f"{dest_prefix}.check source commit ahead of pin (3)", retcode=1
            )
            + api.post_process(
                check_comment,
                f"{dest_prefix}.send dest half-landed comment",
                DEST_HALF_LANDED_TAG,
                "failed to check pin history for fuchsia-review.googlesource.com/3965",
            )
            + api.post_process(
                post_process.DoesNotRun,
                f"{dest_prefix}.update dest pin",
                f"{dest_prefix}.submit dest change",
            )
            + api.post_process(post_process.StatusSuccess)
            + api.post_process(post_process.DropExpectation)
        )

    yield (
        api.test("source_dest_atomic_pin_already_ahead")
        + source_dest_base_data(
            source_status="MERGED",
            include_pin_read=True,
        )
        + api.gitiles.log(
            f"{dest_prefix}.check source commit ahead of pin",
            "empty",
            n=0,
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.pin already up to date",
        )
        + api.post_process(
            set_review_for_change,
            f"{dest_prefix}.set Dependencies-Satisfied +1",
            "fuchsia~3965",
            labels={"Dependencies-Satisfied": 1},
            revision_id=dest_rev,
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.update dest pin",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_pin_already_equal")
        + source_dest_base_data(
            source_status="MERGED",
            include_pin_read=True,
            manifest_old_rev=source_rev,
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.pin already up to date",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.check source commit ahead of pin",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_pin_update_fails")
        + source_dest_base_data(
            include_submodule=True,
            manifest_old_rev="",
        )
        + api.step_data(
            f"{dest_prefix}.update dest pin.git push",
            retcode=1,
        )
        + api.post_process(
            check_commit_message,
            f"{dest_prefix}.update dest pin.git commit",
            expect_rolled=False,
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send dest half-landed comment",
            DEST_HALF_LANDED_TAG,
            "failed to update pin on fuchsia-review.googlesource.com/3965",
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.remove pin checkout",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "failed to update pin on fuchsia-review.googlesource.com/3965",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Post-push direct submit retries NoteDb lag (3 attempts); if all attempts
    # fail, leave Dependencies-Satisfied+1 set and tag the pin patchset as
    # handed off so auto-submit/CQ takes over immediately.
    yield (
        api.test("source_dest_atomic_dest_submit_fails")
        + source_dest_base_data(
            include_submodule=True,
            extra_footers=(
                "Rolled-Repo: https://fuchsia.googlesource.com/third_party/luci-go\n"
                f"Rolled-Commits: {old_pin_rev[:14]}..{source_rev[:14]}\n"
            ),
        )
        + api.step_data(f"{dest_prefix}.submit dest change", retcode=1)
        + api.step_data(f"{dest_prefix}.submit dest change (2)", retcode=1)
        + api.step_data(f"{dest_prefix}.submit dest change (3)", retcode=1)
        + api.post_process(
            check_commit_message,
            f"{dest_prefix}.update dest pin.git commit",
            expect_rolled=True,
        )
        + api.post_process(
            set_review_for_change,
            f"{dest_prefix}.mark dest pin handed off to CQ",
            "fuchsia~3965",
            revision_id=f"pin-{source_rev[:8]}",
            tag=DEST_PIN_HANDED_OFF_TAG,
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.unset Dependencies-Satisfied",
            f"{dest_prefix}.send dest half-landed comment",
            "record half-landed source-dest pairs",
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "failed to submit fuchsia-review.googlesource.com/3965",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Re-fetched source change updated (e.g. rebased during mergeability check)
    # or dest lost readiness: abort and retry on the next iteration.
    yield (
        api.test("source_dest_atomic_source_updated_during_check")
        + source_dest_base_data(include_cv=False, include_tree=False)
        + api.step_data(
            f"{dest_prefix}.fetch source change details",
            api.json.output(source_change_dict(current_revision="rebased-source-rev")),
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "source change updated during check; retrying",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_dest_no_longer_ready_on_refetch")
        + source_dest_base_data(
            include_dest_details=False,
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(
            f"{dest_prefix}.fetch dest change details",
            api.json.output(dest_change_dict(auto_submit=False)),
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "dest change no longer ready; retrying",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Already bot-uploaded dest skips redundant takeover and proceeds end-to-end.
    yield (
        api.test("source_dest_atomic_already_bot_uploaded_skips_takeover")
        + source_dest_base_data(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            dest_cv_patchset=2,
            include_submodule=True,
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.verify dest unchanged before source submit",
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.take over dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Concurrent dest upload during CV/tree/checkout aborts before touching
    # the source or overwriting the new patchset with `git push`.
    yield (
        api.test("source_dest_atomic_dest_updated_before_takeover")
        + source_dest_base_data(include_pin_read=True)
        + api.step_data(
            f"{dest_prefix}.take over dest change.verify dest unchanged before takeover",
            api.json.output(dest_change_dict(current_revision="concurrent-rev")),
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "dest change updated during check; retrying",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.take over dest change.git push",
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.update dest pin",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_dest_updated_before_source_submit")
        + source_dest_base_data(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            dest_cv_patchset=2,
            include_pin_read=True,
        )
        + api.step_data(
            f"{dest_prefix}.verify dest unchanged before source submit",
            api.json.output(dest_change_dict(current_revision="concurrent-rev")),
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "dest change updated during check; retrying",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.update dest pin",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_source_updated_before_source_submit")
        + source_dest_base_data(include_pin_read=True)
        + api.step_data(
            f"{dest_prefix}.verify source unchanged before source submit",
            api.json.output(source_change_dict(current_revision="concurrent-rev")),
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "source change updated during check; retrying",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.set Dependencies-Satisfied +1",
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.update dest pin",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_dest_updated_before_pin_push")
        + source_dest_base_data(include_submodule=True)
        + api.step_data(
            f"{dest_prefix}.update dest pin.verify dest unchanged before pin push",
            api.json.output(dest_change_dict(current_revision="concurrent-rev")),
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "dest change updated during check; retrying",
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send dest half-landed comment",
            DEST_HALF_LANDED_TAG,
            "dest change updated during check; retrying",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Concurrently merged or abandoned dest before pin push must not receive a
    # half-landed comment or be recorded as a half-landed pair.
    yield (
        api.test("source_dest_atomic_dest_abandoned_before_pin_push")
        + source_dest_base_data(include_submodule=True)
        + api.step_data(
            f"{dest_prefix}.update dest pin.verify dest unchanged before pin push",
            api.json.output(dest_change_dict(status="ABANDONED")),
        )
        + api.step_data(
            f"{dest_prefix}.fetch dest details before half-landed alert",
            api.json.output(dest_change_dict(status="ABANDONED")),
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.submit dest change",
            f"{dest_prefix}.send dest half-landed comment",
            "record half-landed source-dest pairs",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # When pin push aborts on a concurrent upload whose new patchset already
    # carries `DEST_HALF_LANDED_TAG`, comment deduplication uses the refreshed
    # dest details rather than the stale pre-takeover revision.
    yield (
        api.test("source_dest_atomic_dest_updated_before_pin_push_dedups_refreshed")
        + source_dest_base_data(include_submodule=True)
        + api.step_data(
            f"{dest_prefix}.update dest pin.verify dest unchanged before pin push",
            api.json.output(
                dest_change_dict(
                    current_revision="concurrent-rev",
                    current_revision_number=4,
                )
            ),
        )
        + api.step_data(
            f"{dest_prefix}.fetch dest details before half-landed alert",
            api.json.output(
                dest_change_dict(
                    current_revision="concurrent-rev",
                    current_revision_number=4,
                    messages=[
                        {"_revision_number": 4, "tag": DEST_HALF_LANDED_TAG},
                    ],
                )
            ),
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.submit dest change",
            f"{dest_prefix}.send dest half-landed comment",
        )
        + api.post_process(
            post_process.PropertyEquals,
            HALF_LANDED_PAIRS_PROPERTY,
            [
                {
                    "dest_url": "https://fuchsia-review.googlesource.com/c/fuchsia/+/3965",
                    "source_url": "https://fuchsia-review.googlesource.com/c/third_party/luci-go/+/13532",
                    "reason": "dest change updated during check; retrying",
                }
            ],
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Direct submission rejects QUICK_DRY_RUN and requires a Mega-CQ run when
    # Mega-CQ+1 is approved.
    yield (
        api.test("source_dest_atomic_quick_dry_run_rejected")
        + source_dest_base_data(
            include_cv=False,
            include_tree=False,
        )
        + fetch_cv_run_test_data(
            "fuchsia",
            "3965",
            "fuchsia~3965",
            mode="QUICK_DRY_RUN",
            expect_tryjob_lookup=False,
        )
        + fetch_cv_run_test_data(
            "fuchsia",
            "13532",
            "fuchsia~3965",
            mode="DRY_RUN",
        )
        + api.post_process(
            set_review_for_change,
            f"{dest_prefix}.set CQ +1",
            "fuchsia~3965",
            labels={"Commit-Queue": 1},
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_mega_cq_requires_mega_run")
        + source_dest_base_data(
            dest_mega_cq=True,
            include_cv=False,
            include_tree=False,
        )
        + fetch_cv_run_test_data(
            "fuchsia",
            "3965",
            "fuchsia~3965",
            mode="DRY_RUN",
            expect_tryjob_lookup=False,
        )
        + fetch_cv_run_test_data(
            "fuchsia",
            "13532",
            "fuchsia~3965",
            mode="DRY_RUN",
        )
        + api.post_process(
            set_review_for_change,
            f"{dest_prefix}.set CQ +1",
            "fuchsia~3965",
            labels={"Commit-Queue": 1},
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_mega_cq_passes")
        + source_dest_base_data(
            dest_mega_cq=True,
            dest_cv_mode="CQ_MODE_MEGA_DRY_RUN",
            include_submodule=True,
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Dest commit dropped during rebase (diff already in dest_branch): abort
    # before touching source or amending dest_branch's tip commit.
    yield (
        api.test("source_dest_atomic_empty_after_rebase")
        + source_dest_base_data()
        + api.step_data(
            f"{dest_prefix}.checkout dest change.get rebased dest commit message",
            api.raw_io.stream_output_text(
                "Unrelated dest commit\n\nChange-Id: Iother\n"
            ),
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "dest change fuchsia-review.googlesource.com/3965 became empty after rebase",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.update dest pin",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Submodule mismatch in `.gitmodules` fails cleanly as a StepFailure during
    # checkout before touching the source CL rather than crashing the build.
    yield (
        api.test("source_dest_atomic_submodule_mismatch_fails_before_source")
        + source_dest_base_data(
            include_pin_read=True,
            include_takeover_submodule=False,
        )
        + api.git.list_submodules(
            f"{dest_prefix}.checkout dest change.list submodules",
            "",
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "failed to check out fuchsia-review.googlesource.com/3965",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.update dest pin",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # If `gerrit.submit` fails after the change actually merged server-side
    # (e.g. RPC timeout), proceed without crashing on unset DS+1.
    yield (
        api.test("source_dest_atomic_submit_timeout_already_merged")
        + source_dest_base_data(include_submodule=True)
        + api.step_data(f"{dest_prefix}.submit source change", retcode=1)
        + api.step_data(
            f"{dest_prefix}.check status after failed submit source change",
            api.json.output(source_change_dict(status="MERGED")),
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.unset Dependencies-Satisfied",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # If replication lag hides MERGED on the initial status check and unsetting
    # DS+1 then fails because the change is closed, re-checking and finding
    # MERGED treats the submit as succeeded instead of failing the build.
    yield (
        api.test("source_dest_atomic_submit_timeout_merged_after_unset_fails")
        + source_dest_base_data(include_submodule=True)
        + api.step_data(f"{dest_prefix}.submit source change", retcode=1)
        + api.step_data(f"{dest_prefix}.unset Dependencies-Satisfied", retcode=1)
        + api.step_data(f"{dest_prefix}.unset Dependencies-Satisfied (2)", retcode=1)
        + api.step_data(f"{dest_prefix}.unset Dependencies-Satisfied (3)", retcode=1)
        + api.step_data(
            f"{dest_prefix}.recheck status after failed unset on submit source change",
            api.json.output(source_change_dict(status="MERGED")),
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.recheck status after failed unset on submit source change",
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # If `gerrit.submit` fails because the change was concurrently abandoned,
    # skip unsetting DS+1 (which Gerrit rejects on closed changes).
    yield (
        api.test("source_dest_atomic_submit_fails_abandoned_skips_unset")
        + source_dest_base_data(include_pin_read=True)
        + api.step_data(f"{dest_prefix}.submit source change", retcode=1)
        + api.step_data(
            f"{dest_prefix}.check status after failed submit source change",
            api.json.output(source_change_dict(status="ABANDONED")),
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.unset Dependencies-Satisfied",
            f"{dest_prefix}.update dest pin",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Transient tree-status lookup errors fail closed for just this pair rather
    # than aborting the multi-host polling build.
    yield (
        api.test("source_dest_atomic_tree_status_error_fails_closed")
        + source_dest_base_data(include_tree=False)
        + api.luci_config.mock_config(
            "turquoise",
            "commit-queue.cfg",
            mock_cq_cfg,
            nesting=dest_tree_nest,
        )
        + api.step_data(
            f"{dest_tree_nest}.get current tree status",
            retcode=1,
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "failed to check tree status for fuchsia",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.checkout dest change",
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Empty manifest revision (`commits_ahead is None`) fails closed: updates
    # the pin and hands off to CQ rather than direct-submitting or claiming the
    # pin is already up to date.
    yield (
        api.test("source_dest_atomic_empty_manifest_rev_hands_off")
        + source_dest_base_data(
            source_status="MERGED",
            include_submodule=True,
            manifest_old_rev="",
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.update dest pin.git push",
            f"{dest_prefix}.mark dest pin handed off to CQ",
            f"{dest_prefix}.intermediate source commits found, handing off to CQ",
        )
        + api.post_process(
            set_review_for_change,
            f"{dest_prefix}.mark dest pin handed off to CQ",
            "fuchsia~3965",
            revision_id=f"pin-{source_rev[:8]}",
            tag=DEST_PIN_HANDED_OFF_TAG,
        )
        + api.post_process(
            check_commit_message,
            f"{dest_prefix}.update dest pin.git commit",
            expect_rolled=False,
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.pin already up to date",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_non_matching_pair_falls_back")
        + source_dest_options(
            extra_rollers=[
                # Incomplete pin_config is ignored.
                gds_options.Options.Roller(
                    source_repo="https://fuchsia.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/myProject",
                    pin_config=gds_options.Options.PinConfig(
                        manifest="manifests/all",
                    ),
                ),
                # Duplicate pin_config rollers on the same edge are excluded as
                # ambiguous, falling back to sibling handling.
                gds_options.Options.Roller(
                    source_repo="https://fuchsia.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/myProject",
                    pin_config=gds_options.Options.PinConfig(
                        manifest="manifests/all",
                        element_type="project",
                        element_name="myProject@a",
                    ),
                ),
                gds_options.Options.Roller(
                    source_repo="https://fuchsia.googlesource.com/myProject",
                    dest_repo="https://other.googlesource.com/myProject",
                    pin_config=gds_options.Options.PinConfig(
                        manifest="manifests/all",
                        element_type="project",
                        element_name="myProject@b",
                    ),
                ),
            ]
        )
        + change_query_test_data(
            "other", depends_on=["fuchsia:I12345"], auto_submit=True
        )
        + get_dependency_status_test_data(
            "other",
            "I12345",
            "myProject~3965",
            dep_host="fuchsia",
            depends_on=["other:I8473b95934b5732ac55d26311a706c9c2bde9939"],
            submitted=False,
            auto_submit=True,
        )
        + fetch_cv_run_test_data("other", "3965", "myProject~3965", dep_host="other")
        + fetch_cv_run_test_data("other", "13532", "myProject~3965", dep_host="fuchsia")
        + api.post_process(
            post_process.MustRun,
            "other.change myProject~3965.set Dependencies-Satisfied +1",
            "other.change myProject~3965.set Dependencies-Satisfied +1 (2)",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "other.change myProject~3965.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # CQ-handoff tagging retries NoteDb lag (max_attempts=3) and remains
    # non-fatal if all retries fail because DS+1 was already pushed.
    yield (
        api.test("source_dest_atomic_handoff_tag_retries_and_survives_failure")
        + source_dest_base_data(include_submodule=True)
        + api.gitiles.log(
            f"{dest_prefix}.check source commit ahead of pin",
            "intermediate",
            n=2,
        )
        + api.step_data(f"{dest_prefix}.mark dest pin handed off to CQ", retcode=1)
        + api.step_data(f"{dest_prefix}.mark dest pin handed off to CQ (2)", retcode=1)
        + api.step_data(f"{dest_prefix}.mark dest pin handed off to CQ (3)", retcode=1)
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.mark dest pin handed off to CQ (3)",
            f"{dest_prefix}.intermediate source commits found, handing off to CQ",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Search-index lag reporting source as NEW when dest already carries a
    # bot-authored pin recovery tag must retry instead of misclassifying dest
    # as a placeholder takeover.
    yield (
        api.test("source_dest_atomic_source_lag_with_bot_pin_tag_retries")
        + source_dest_base_data(
            source_status="NEW",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            dest_messages=[
                {
                    "_revision_number": 3,
                    "tag": DEST_PIN_HANDED_OFF_TAG,
                    "author": {"email": bot_account},
                },
            ],
            include_cv=False,
            include_tree=False,
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "source merge not yet visible in search index; retrying",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send takeover CV expired comment",
            f"{dest_prefix}.send merge conflict comment",
            f"{dest_prefix}.submit source change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Dry run when source is already merged and pre-takeover CV is missing/expired
    # must log the half-landed comment in dry-run mode and report the pair in
    # output properties and summary markdown without failing the build.
    yield (
        api.test("source_dest_atomic_takeover_cv_expired_source_merged_dry_run")
        + source_dest_base_data(
            dry_run=True,
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            dest_cv_patchset=1,
            include_tree=False,
        )
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "pre-takeover CV run missing or expired while waiting on bot "
            "takeover patchset",
        )
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.send dest half-landed comment",
            "record half-landed source-dest pairs",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send takeover CV expired comment",
        )
        + api.post_process(
            post_process.PropertyEquals,
            HALF_LANDED_PAIRS_PROPERTY,
            [
                {
                    "dest_url": "https://fuchsia-review.googlesource.com/c/fuchsia/+/3965",
                    "source_url": "https://fuchsia-review.googlesource.com/c/third_party/luci-go/+/13532",
                    "reason": (
                        "pre-takeover CV run missing or expired while "
                        "waiting on bot takeover patchset"
                    ),
                }
            ],
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            r"Half-landed source-dest pairs \(dry run\):",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Failing to restore DS+1 (e.g. HTTP 409) on HANDED_OFF or already_pinned
    # aborts cleanly without submitting or clearing alerts.
    yield (
        api.test("source_dest_atomic_handed_off_restore_ds_fails")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            dest_messages=[
                {
                    "_revision_number": 3,
                    "tag": DEST_PIN_HANDED_OFF_TAG,
                    "author": {"email": bot_account},
                },
            ],
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(f"{dest_prefix}.set Dependencies-Satisfied +1", retcode=1)
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "failed to restore DS+1 on fuchsia-review.googlesource.com/3965",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("source_dest_atomic_already_pinned_set_ds_fails")
        + source_dest_base_data(
            source_status="MERGED",
            include_pin_read=True,
            manifest_old_rev=source_rev,
        )
        + api.step_data(f"{dest_prefix}.set Dependencies-Satisfied +1", retcode=1)
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "failed to set DS+1 on fuchsia-review.googlesource.com/3965",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # In a multi-iteration build, a half-landed failure recorded in iteration 0
    # is pruned before exiting if the dest CL merged externally before the
    # build finished.
    iter0_dest = "0.fuchsia.change fuchsia~3965"
    yield (
        api.test("source_dest_atomic_multi_iteration_prunes_merged_failure")
        + api.buildbucket.raw_swarming_build_message(
            task_service_account=bot_account,
        )
        + source_dest_options(repeat_duration_seconds=30)
        + api.time.step(16)
        + api.step_data(
            "0.fuchsia.get changes",
            api.json.output(
                [
                    dest_change_dict(
                        uploader_id=1003,
                        uploader_email=bot_account,
                        current_revision=takeover_rev,
                        current_revision_number=3,
                        revision_kind="REWORK",
                        submit_requirements=[
                            {
                                "status": "UNSATISFIED",
                                "name": "Dependencies-Satisfied",
                            },
                            {"status": "UNSATISFIED", "name": "Review-Enforcement"},
                        ],
                    )
                ]
            ),
        )
        + api.step_data(
            f"{iter0_dest}.get dependency status for fuchsia:{source_cid}",
            api.json.output([source_change_dict(status="MERGED")]),
        )
        + api.step_data(
            f"{iter0_dest}.fetch dest details for half-landed check",
            api.json.output(
                dest_change_dict(
                    uploader_id=1003,
                    uploader_email=bot_account,
                    current_revision=takeover_rev,
                    current_revision_number=3,
                    revision_kind="REWORK",
                    submit_requirements=[
                        {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                        {"status": "UNSATISFIED", "name": "Review-Enforcement"},
                    ],
                )
            ),
        )
        + api.step_data("1.fuchsia.get changes", api.json.output([]))
        + api.step_data(
            "recheck half-landed dest 3965",
            api.json.output(dest_change_dict(status="MERGED")),
        )
        + api.post_process(
            post_process.MustRun,
            f"{iter0_dest}.send dest half-landed comment",
            "recheck half-landed dest 3965",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "record half-landed source-dest pairs",
        )
        + api.post_process(
            post_process.PropertiesDoNotContain,
            HALF_LANDED_PAIRS_PROPERTY,
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Transient `get mergeable` RPC failures on a bot placeholder patchset with
    # `source_merged=True` must retry without posting a false merge-conflict
    # half-landed alert or failing the build.
    yield (
        api.test("source_dest_atomic_half_landed_placeholder_mergeable_rpc_fails")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            extra_revisions=takeover_dest_extra_revisions(),
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(f"{dest_prefix}.get mergeable", retcode=1)
        + api.step_data(f"{dest_prefix}.get mergeable (2)", retcode=1)
        + api.step_data(f"{dest_prefix}.get mergeable (3)", retcode=1)
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send merge conflict comment",
            f"{dest_prefix}.send dest half-landed comment",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # `_alert_if_bot_dest_half_landed` must ignore search-index lag when NoteDb
    # already shows `Dependencies-Satisfied+1` approved.
    ds_approved_dest = dest_change_dict(
        uploader_id=1003,
        uploader_email=bot_account,
        current_revision=takeover_rev,
        current_revision_number=3,
        revision_kind="REWORK",
        submit_requirements=[
            {"status": "SATISFIED", "name": "Dependencies-Satisfied"},
            {"status": "UNSATISFIED", "name": "Review-Enforcement"},
        ],
    )
    ds_approved_dest["labels"]["Dependencies-Satisfied"] = {
        "approved": {"_account_id": 1003}
    }
    yield (
        api.test("source_dest_atomic_half_landed_guard_ds_already_approved")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision=takeover_rev,
            current_revision_number=3,
            revision_kind="REWORK",
            dest_submit_requirements=[
                {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                {"status": "UNSATISFIED", "name": "Review-Enforcement"},
            ],
            include_dest_details=False,
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(
            f"{dest_prefix}.fetch dest details for half-landed check",
            api.json.output(ds_approved_dest),
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send dest half-landed comment",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Multi-iteration pruning keeps open failures when recheck still sees
    # status=NEW, and in-build recovery clears a recorded failure before exit.
    yield (
        api.test("source_dest_atomic_multi_iteration_keeps_open_failure")
        + api.buildbucket.raw_swarming_build_message(
            task_service_account=bot_account,
        )
        + source_dest_options(repeat_duration_seconds=30)
        + api.time.step(16)
        + api.step_data(
            "0.fuchsia.get changes",
            api.json.output(
                [
                    dest_change_dict(
                        uploader_id=1003,
                        uploader_email=bot_account,
                        current_revision=takeover_rev,
                        current_revision_number=3,
                        revision_kind="REWORK",
                        submit_requirements=[
                            {
                                "status": "UNSATISFIED",
                                "name": "Dependencies-Satisfied",
                            },
                            {"status": "UNSATISFIED", "name": "Review-Enforcement"},
                        ],
                    )
                ]
            ),
        )
        + api.step_data(
            f"{iter0_dest}.get dependency status for fuchsia:{source_cid}",
            api.json.output([source_change_dict(status="MERGED")]),
        )
        + api.step_data(
            f"{iter0_dest}.fetch dest details for half-landed check",
            api.json.output(
                dest_change_dict(
                    uploader_id=1003,
                    uploader_email=bot_account,
                    current_revision=takeover_rev,
                    current_revision_number=3,
                    revision_kind="REWORK",
                    submit_requirements=[
                        {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                        {"status": "UNSATISFIED", "name": "Review-Enforcement"},
                    ],
                )
            ),
        )
        + api.step_data("1.fuchsia.get changes", api.json.output([]))
        + api.step_data(
            "recheck half-landed dest 3965",
            api.json.output(dest_change_dict(status="NEW")),
        )
        + api.post_process(
            post_process.MustRun,
            "recheck half-landed dest 3965",
            "record half-landed source-dest pairs",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    iter1_dest = "1.fuchsia.change fuchsia~3965"
    yield (
        api.test("source_dest_atomic_multi_iteration_in_build_recovery_clears_failure")
        + source_dest_base_data(
            source_status="MERGED",
            repeat_duration_seconds=20,
        )
        + api.step_data(
            f"{iter0_dest}.checkout dest change.jiri init",
            retcode=1,
        )
        + api.jiri.read_manifest_element(
            "third_party/luci-go",
            {
                "name": "third_party/luci-go",
                "remote": "https://fuchsia.googlesource.com/third_party/luci-go",
                "revision": source_rev,
                "path": "third_party/luci-go",
            },
            step_name=f"{iter1_dest}.checkout dest change.read manifest element",
        )
        + api.git.list_submodules(
            f"{iter1_dest}.checkout dest change.list submodules",
            "submodule.third_party/luci-go.path=third_party/luci-go\n"
            "submodule.third_party/luci-go.url="
            "https://fuchsia.googlesource.com/third_party/luci-go\n",
        )
        + api.post_process(
            post_process.MustRun,
            f"{iter0_dest}.send dest half-landed comment",
            f"{iter1_dest}.pin already up to date",
            f"{iter1_dest}.set Dependencies-Satisfied +1",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "recheck half-landed dest 3965",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Once `DEST_HALF_LANDED_TAG` was already posted on the current patchset in
    # a prior build, subsequent builds deduplicate the comment while still
    # surfacing the pair in output properties and summary markdown.
    already_alerted_dest = dest_change_dict(
        uploader_id=1003,
        uploader_email=bot_account,
        current_revision="pin-rev",
        current_revision_number=3,
        submit_requirements=[
            {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
            {"status": "UNSATISFIED", "name": "Code-Review"},
        ],
        messages=[
            {"_revision_number": 3, "tag": DEST_HALF_LANDED_TAG},
        ],
    )
    yield (
        api.test("source_dest_atomic_half_landed_already_alerted_succeeds")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision="pin-rev",
            current_revision_number=3,
            dest_submit_requirements=[
                {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                {"status": "UNSATISFIED", "name": "Code-Review"},
            ],
            dest_messages=[
                {"_revision_number": 3, "tag": DEST_HALF_LANDED_TAG},
            ],
            include_dest_details=False,
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(
            f"{dest_prefix}.fetch dest details for half-landed check",
            api.json.output(already_alerted_dest),
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send dest half-landed comment",
        )
        + api.post_process(
            post_process.PropertyEquals,
            HALF_LANDED_PAIRS_PROPERTY,
            [
                {
                    "dest_url": "https://fuchsia-review.googlesource.com/c/fuchsia/+/3965",
                    "source_url": "https://fuchsia-review.googlesource.com/c/third_party/luci-go/+/13532",
                    "reason": "unsatisfied submit requirements: Code-Review",
                }
            ],
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            "Failed to finish source-dest atomic submission",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # If dest was concurrently abandoned when direct submit failed, do not tag
    # it as handed off or post a half-landed comment.
    yield (
        api.test("source_dest_atomic_dest_submit_fails_concurrently_abandoned")
        + source_dest_base_data(include_submodule=True)
        + api.step_data(f"{dest_prefix}.submit dest change", retcode=1)
        + api.step_data(f"{dest_prefix}.submit dest change (2)", retcode=1)
        + api.step_data(f"{dest_prefix}.submit dest change (3)", retcode=1)
        + api.step_data(
            f"{dest_prefix}.check status after failed submit dest change",
            api.json.output(dest_change_dict(status="ABANDONED")),
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.unset Dependencies-Satisfied",
            f"{dest_prefix}.mark dest pin handed off to CQ",
            f"{dest_prefix}.send dest half-landed comment",
            "record half-landed source-dest pairs",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # `_alert_if_bot_dest_half_landed` re-verifies search-index readiness
    # against NoteDb so WIP / missing auto-submit still alert, live-RPC
    # unsubmitted parent changes still alert, and stale index lag or
    # transiently empty SRs do not trigger false alerts.
    wip_bot_dest = {
        **dest_change_dict(
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision="pin-rev",
            current_revision_number=3,
        ),
        "work_in_progress": True,
    }
    yield (
        api.test("source_dest_atomic_half_landed_bot_dest_wip")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision="pin-rev",
            current_revision_number=3,
            include_dest_details=False,
            include_cv=False,
            include_tree=False,
        )
        + api.step_data("fuchsia.get changes", api.json.output([wip_bot_dest]))
        + api.step_data(
            f"{dest_prefix}.fetch dest details for half-landed check",
            api.json.output(wip_bot_dest),
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send dest half-landed comment",
            DEST_HALF_LANDED_TAG,
            "work in progress",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    no_autosubmit_bot_dest = dest_change_dict(
        auto_submit=False,
        uploader_id=1003,
        uploader_email=bot_account,
        current_revision="pin-rev",
        current_revision_number=3,
    )
    yield (
        api.test("source_dest_atomic_half_landed_bot_dest_missing_auto_submit")
        + source_dest_base_data(
            source_status="MERGED",
            dest_auto_submit=False,
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision="pin-rev",
            current_revision_number=3,
            include_dest_details=False,
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(
            f"{dest_prefix}.fetch dest details for half-landed check",
            api.json.output(no_autosubmit_bot_dest),
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send dest half-landed comment",
            DEST_HALF_LANDED_TAG,
            "missing auto-submit",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    ready_bot_dest = dest_change_dict(
        uploader_id=1003,
        uploader_email=bot_account,
        current_revision="pin-rev",
        current_revision_number=3,
    )
    yield (
        api.test("source_dest_atomic_half_landed_bot_dest_unsubmitted_parent")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision="pin-rev",
            current_revision_number=3,
            include_dest_details=False,
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(
            f"{dest_prefix}.fetch unsubmitted parent changes",
            api.json.output({"changes": [{"_number": 3964}, {"_number": 3965}]}),
        )
        + api.step_data(
            f"{dest_prefix}.fetch dest details for half-landed check",
            api.json.output(ready_bot_dest),
        )
        + api.post_process(
            check_comment,
            f"{dest_prefix}.send dest half-landed comment",
            DEST_HALF_LANDED_TAG,
            "found unsubmitted parent changes",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    for case_name, notedb_dest in [
        ("stale_index_resolved", ready_bot_dest),
        (
            "transient_empty_srs",
            dest_change_dict(
                uploader_id=1003,
                uploader_email=bot_account,
                current_revision="pin-rev",
                current_revision_number=3,
                submit_requirements=[],
            ),
        ),
    ]:
        yield (
            api.test(f"source_dest_atomic_half_landed_guard_{case_name}")
            + source_dest_base_data(
                source_status="MERGED",
                uploader_id=1003,
                uploader_email=bot_account,
                current_revision="pin-rev",
                current_revision_number=3,
                dest_submit_requirements=[
                    {"status": "UNSATISFIED", "name": "Dependencies-Satisfied"},
                    {"status": "UNSATISFIED", "name": "Code-Review"},
                ],
                include_dest_details=False,
                include_cv=False,
                include_tree=False,
            )
            + api.step_data(
                f"{dest_prefix}.fetch dest details for half-landed check",
                api.json.output(notedb_dest),
            )
            + api.post_process(
                post_process.DoesNotRun,
                f"{dest_prefix}.send dest half-landed comment",
                "record half-landed source-dest pairs",
            )
            + api.post_process(post_process.StatusSuccess)
            + api.post_process(post_process.DropExpectation)
        )

    # Human pre-pinned base PS2 (when source already merged, skipping takeover)
    # followed by a bot `NO_CODE_CHANGE` pin PS3 tagged `DEST_PIN_HANDED_OFF_TAG`
    # still enters HANDED_OFF recovery and restores DS+1 for CQ.
    pin_rolled_footers = (
        "Rolled-Repo: https://fuchsia.googlesource.com/third_party/luci-go\n"
        f"Rolled-Commits: {old_pin_rev[:14]}..{source_rev[:14]}\n"
    )
    yield (
        api.test("source_dest_atomic_resume_human_pre_pinned_bot_trivial_pin")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision="bot-trivial-pin-rev",
            current_revision_number=3,
            revision_kind="NO_CODE_CHANGE",
            extra_footers=pin_rolled_footers,
            extra_revisions=takeover_dest_extra_revisions(),
            dest_messages=[
                {
                    "_revision_number": 3,
                    "tag": DEST_PIN_HANDED_OFF_TAG,
                    "author": {"email": bot_account},
                },
            ],
            include_cv=False,
            include_tree=False,
        )
        + api.post_process(
            set_review_for_change,
            f"{dest_prefix}.set Dependencies-Satisfied +1",
            "fuchsia~3965",
            labels={"Dependencies-Satisfied": 1},
            revision_id="bot-trivial-pin-rev",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.checkout dest change",
            f"{dest_prefix}.update dest pin",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # `_submit_source_and_fetch_sha` aborts cleanly if setting DS+1 on source
    # fails (e.g. HTTP 409 from concurrent upload) without calling submit.
    yield (
        api.test("source_dest_atomic_source_set_ds_fails")
        + source_dest_base_data(include_pin_read=True)
        + api.step_data(f"{dest_prefix}.set Dependencies-Satisfied +1", retcode=1)
        + api.post_process(
            post_process.StepTextEquals,
            dest_prefix,
            "failed to set DS+1 on fuchsia-review.googlesource.com/13532",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.submit source change",
            f"{dest_prefix}.update dest pin",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # If a concurrent newer patchset is uploaded on dest during post-push direct
    # submit, abort without tagging the superseded pin patchset as handed off.
    superseded_dest = dest_change_dict(
        uploader_id=3873,
        uploader_email="author@google.com",
        current_revision="newer-human-rev",
        current_revision_number=4,
        revision_kind="REWORK",
        extra_revisions={
            f"pin-{source_rev[:8]}": {
                "_number": 3,
                "kind": "REWORK",
                "ref": "refs/changes/65/3965/3",
                "uploader": {"_account_id": 1003, "email": bot_account},
            },
        },
    )
    yield (
        api.test("source_dest_atomic_dest_submit_fails_concurrent_upload")
        + source_dest_base_data(include_submodule=True)
        + api.step_data(f"{dest_prefix}.submit dest change", retcode=1)
        + api.step_data(f"{dest_prefix}.submit dest change (2)", retcode=1)
        + api.step_data(f"{dest_prefix}.submit dest change (3)", retcode=1)
        + api.step_data(
            f"{dest_prefix}.check status after failed submit dest change",
            api.json.output(superseded_dest),
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.unset Dependencies-Satisfied",
            f"{dest_prefix}.mark dest pin handed off to CQ",
            f"{dest_prefix}.send dest half-landed comment",
            "record half-landed source-dest pairs",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # If NoteDb lag hides ABANDONED or a concurrent source upload on the first
    # status check so `_unset_dependency_satisfied` fails (e.g. HTTP 409), the
    # recheck absorbs the failure instead of aborting the entire polling build.
    superseded_source = {
        **source_change_dict(current_revision="newer-source-rev"),
        "revisions": {
            source_rev: {"_number": 2},
            "newer-source-rev": {"_number": 3},
        },
    }
    for case_name, rechecked_source in [
        ("abandoned_lag", source_change_dict(status="ABANDONED")),
        ("superseded_lag", superseded_source),
    ]:
        yield (
            api.test(f"source_dest_atomic_source_submit_unset_recheck_{case_name}")
            + source_dest_base_data(include_pin_read=True)
            + api.step_data(f"{dest_prefix}.submit source change", retcode=1)
            + api.step_data(f"{dest_prefix}.unset Dependencies-Satisfied", retcode=1)
            + api.step_data(
                f"{dest_prefix}.unset Dependencies-Satisfied (2)", retcode=1
            )
            + api.step_data(
                f"{dest_prefix}.unset Dependencies-Satisfied (3)", retcode=1
            )
            + api.step_data(
                f"{dest_prefix}.recheck status after failed unset on submit source change",
                api.json.output(rechecked_source),
            )
            + api.post_process(
                post_process.DoesNotRun,
                f"{dest_prefix}.update dest pin",
                f"{dest_prefix}.submit dest change",
            )
            + api.post_process(post_process.StatusSuccess)
            + api.post_process(post_process.DropExpectation)
        )

    # If a concurrent upload superseded the source CL while keeping DS+1 (e.g.
    # across a trivial rebase), clear DS+1 on the refreshed current revision
    # rather than the superseded one.
    superseded_source_with_ds = {
        **superseded_source,
        "labels": {
            **superseded_source["labels"],
            "Dependencies-Satisfied": {"approved": {"_account_id": 1003}},
        },
    }
    yield (
        api.test("source_dest_atomic_source_submit_superseded_keeps_ds_unsets_current")
        + source_dest_base_data(include_pin_read=True)
        + api.step_data(f"{dest_prefix}.submit source change", retcode=1)
        + api.step_data(
            f"{dest_prefix}.check status after failed submit source change",
            api.json.output(superseded_source_with_ds),
        )
        + api.post_process(
            set_review_for_change,
            f"{dest_prefix}.unset Dependencies-Satisfied",
            "third_party/luci-go~13532",
            labels={"Dependencies-Satisfied": 0},
            revision_id="newer-source-rev",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.update dest pin",
            f"{dest_prefix}.submit dest change",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Transient `get mergeable` RPC failures on `HANDED_OFF` dest patchsets
    # must bail without posting conflict or half-landed comments.
    yield (
        api.test("source_dest_atomic_half_landed_bot_dest_mergeable_rpc_fails")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision="pin-rev",
            current_revision_number=3,
            dest_messages=[
                {
                    "_revision_number": 3,
                    "tag": DEST_PIN_HANDED_OFF_TAG,
                    "author": {"email": bot_account},
                },
            ],
            include_cv=False,
            include_tree=False,
        )
        + api.step_data(f"{dest_prefix}.get mergeable", retcode=1)
        + api.step_data(f"{dest_prefix}.get mergeable (2)", retcode=1)
        + api.step_data(f"{dest_prefix}.get mergeable (3)", retcode=1)
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.rebase",
            f"{dest_prefix}.send merge conflict comment",
            f"{dest_prefix}.send dest half-landed comment",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # When a `HANDED_OFF` dest patchset reports a merge conflict that
    # auto-rebase resolves cleanly, return and re-evaluate on the next poll
    # without alerting or restoring DS+1 on the stale revision.
    yield (
        api.test("source_dest_atomic_half_landed_bot_dest_conflict_rebased")
        + source_dest_base_data(
            source_status="MERGED",
            uploader_id=1003,
            uploader_email=bot_account,
            current_revision="pin-rev",
            current_revision_number=3,
            dest_messages=[
                {
                    "_revision_number": 3,
                    "tag": DEST_PIN_HANDED_OFF_TAG,
                    "author": {"email": bot_account},
                },
            ],
            include_cv=False,
            include_tree=False,
        )
        + mergeable_test_data("fuchsia~3965", False, gerrit_host="fuchsia")
        + api.post_process(
            post_process.MustRun,
            f"{dest_prefix}.rebase",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"{dest_prefix}.send merge conflict comment",
            f"{dest_prefix}.send dest half-landed comment",
            f"{dest_prefix}.set Dependencies-Satisfied +1",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )
