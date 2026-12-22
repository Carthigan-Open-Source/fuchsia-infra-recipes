# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for rolling a single Bazel-vendored `no_workspace` git_repository."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, cast

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.bazel_git_roller import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    buildbucket_util as buildbucket_util_module,
    cipd_ensure as cipd_ensure_module,
    git as git_module,
    git_checkout as git_checkout_module,
    git_roll_util as git_roll_util_module,
    gitiles as gitiles_module,
    python3 as python3_module,
    raw_result as raw_result_module,
    roll_commit_message as roll_commit_message_module,
    sso as sso_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    file as file_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    cipd_ensure: cipd_ensure_module.API
    context: context_module.API
    git_checkout: git_checkout_module.API
    git_roll_util: git_roll_util_module.API
    json: json_module.API
    python3: python3_module.API
    raw_result: raw_result_module.API
    roll_commit_message: roll_commit_message_module.API
    sso: sso_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    buildbucket: buildbucket_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    git: git_module.TEST_API
    gitiles: gitiles_module.TEST_API
    json: json_module.TEST_API
    path: path_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

DEFAULT_MODULE_FILE = "manifests/third_party/MODULE.bazel"
DEFAULT_VENDOR_SCRIPT = "build/bazel/scripts/update_no_workspace_bazel_vendor_dir.py"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    assert props.remote, "remote is required"
    assert props.name, "name is required"

    with api.context(infra_steps=True):
        if props.roll_options.roller_owners:
            api.step.empty(
                "owners", step_text=", ".join(props.roll_options.roller_owners)
            )

    repo_dir, _ = api.git_checkout(
        props.remote,
        revision=props.remote_ref or "main",
        submodules=False,
        max_attempts=3,
    )

    buildozer = api.cipd_ensure(
        api.resource("cipd.ensure"),
        "fuchsia/third_party/3pp/buildozer/${platform}",
    )
    module_file = props.module_file or DEFAULT_MODULE_FILE
    source_remote, old_rev, module_target = read_module_pin(
        api,
        buildozer=buildozer,
        repo_dir=repo_dir,
        module_file=module_file,
        repo_name=props.name,
    )

    new_rev = api.git_roll_util.resolve_new_revision(
        source_remote,
        props.default_ref or "refs/heads/main",
        old_rev=old_rev,
        min_baking_delay_days=props.min_baking_delay_days,
        readonly=props.roll_options.dry_run,
        allow_gerrit_changes=True,
    )
    assert new_rev, "failed to resolve commit to roll"

    pres = api.step.empty("roll output properties").presentation
    pres.properties[f"{module_file}[{props.name}]"] = api.git_roll_util.output_property(
        remote=source_remote,
        repo_short_name=props.name,
        old_rev=old_rev,
        new_rev=new_rev,
    )

    if new_rev == old_rev:
        api.step.empty("nothing to roll", step_text="module pin up-to-date")
        return api.auto_roller.nothing_to_roll()

    roll = api.git_roll_util.get_roll(
        repo_url=source_remote,
        repo_short_name=props.name,
        old_rev=old_rev,
        new_rev=new_rev,
    )

    bazel = api.cipd_ensure(
        api.resource("cipd.ensure"),
        "fuchsia/third_party/3pp/bazel/${platform}",
    )
    vendor_script_rel = props.vendor_script or DEFAULT_VENDOR_SCRIPT
    with api.context(cwd=repo_dir):
        api.step(
            "update module pin",
            [buildozer, f'set commit "{new_rev}"', module_target],
        )
        if props.readme_path:
            api.git_roll_util.update_readme_fuchsia(
                repo_dir / props.readme_path,
                fetch_cwd=repo_dir,
                roll=roll,
            )
        api.python3(
            "update bazel vendor dir",
            [
                repo_dir / vendor_script_rel,
                "--bazel",
                bazel,
                "--repo-root",
                repo_dir,
                f"--repo=@@+third_party+{props.name}",
            ],
        )

    author_override = api.git_roll_util.get_author_override(roll)
    commit_message = api.roll_commit_message.format(
        roll,
        send_comment=props.send_comment,
    )

    props.roll_options.commit_untracked = True
    if props.remote_ref and not props.roll_options.upstream_ref:
        props.roll_options.upstream_ref = props.remote_ref

    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=repo_dir,
        commit_message=commit_message,
        author_override=author_override,
        raise_on_failure=False,
    )
    return api.auto_roller.raw_result(change)


def read_module_pin(
    api: DEPS,
    *,
    buildozer: config_types.Path,
    repo_dir: config_types.Path,
    module_file: str,
    repo_name: str,
) -> tuple[str, str, str]:
    module_target = f"{repo_dir / module_file}:{repo_name}"
    with api.context(cwd=repo_dir, infra_steps=True):
        print_output = api.step(
            f"read module pin for {repo_name}",
            [buildozer, "-output_json", "print remote commit", module_target],
            stdout=api.json.output(),
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, api.json.test_api
            ).output_stream({}),
        ).stdout
    records = print_output.get("records", ())
    fields = records[0].get("fields", ()) if len(records) == 1 else ()
    raw_remote = fields[0].get("text") if len(fields) == 2 else None
    old_rev = fields[1].get("text") if len(fields) == 2 else None
    if not (raw_remote and old_rev):
        raise api.step.StepFailure(
            f"expected 'remote' and 'commit' on {module_file}:{repo_name}, "
            f"got {print_output!r}"
        )
    if raw_remote.startswith("sso://"):
        with api.context(infra_steps=True):
            api.sso.configure_insteadof(raw_remote)
    return api.sso.sso_to_https(raw_remote), old_rev, module_target


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    LUCI_GO_REMOTE = "https://fuchsia.googlesource.com/third_party/luci-go"
    OLD_REV = "123abc"
    NEW_REV = "fc4dc762688d2263b254208f444f5c0a4b91bc07"
    CL_REV = api.gitiles.hash("fake A hash 0")

    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        remote = kwargs.get("remote", "https://fuchsia.googlesource.com/fuchsia")
        props: dict[str, Any] = {
            "remote": remote,
            "name": "luci-go",
            "roll_options": api.auto_roller.Options(remote=remote),
        }
        props.update(kwargs)
        return api.properties(InputProperties(**props))

    def module_pin(
        remote: str,
        commit: str,
        *,
        repo_name: str = "luci-go",
    ) -> recipe_test_api.TestData:
        return api.step_data(
            f"read module pin for {repo_name}",
            stdout=api.json.output(
                {
                    "records": [
                        {
                            "fields": [
                                {"text": remote},
                                {"text": commit},
                            ]
                        }
                    ]
                }
            ),
        )

    def test(name: str, **kwargs: Any) -> recipe_test_api.TestData:
        kwargs.setdefault("repo", "third_party/luci-go")
        return api.buildbucket_util.test(name, **kwargs)

    # Post-submit roll with owners, remote_ref, and explicit README.fuchsia update.
    yield (
        test("roll", revision=NEW_REV)
        + properties(
            remote_ref="refs/heads/releases/f34",
            readme_path="third_party/luci-go/README.fuchsia",
            send_comment=True,
            roll_options=api.auto_roller.Options(
                remote="https://fuchsia.googlesource.com/fuchsia",
                roller_owners=["nobody@google.com"],
            ),
        )
        + module_pin(LUCI_GO_REMOTE, OLD_REV)
        + api.path.exists(
            api.path.start_dir.joinpath(
                "fuchsia-fuchsia",
                "third_party",
                "luci-go",
                "README.fuchsia",
            )
        )
        + api.gitiles.log(
            "log luci-go",
            "A",
            n=1,
            add_change_id=True,
            extra_footers={"GitOrigin-RevId": "upstream456"},
        )
        + api.step_data(
            "read README.fuchsia",
            api.file.read_text(
                f"URL: https://chromium.googlesource.com/infra/luci/luci-go\n"
                f"Revision: {OLD_REV}"
            ),
        )
        + api.auto_roller.success()
        + api.post_process(post_process.MustRun, "owners")
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch",
            ["origin", "releases/f34"],
        )
        + api.post_process(
            post_process.PropertyEquals,
            "manifests/third_party/MODULE.bazel[luci-go]",
            {
                "name": "luci-go",
                "old": OLD_REV,
                "new": NEW_REV,
                "remote": LUCI_GO_REMOTE,
            },
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update module pin",
            [
                f'set commit "{NEW_REV}"',
                "[START_DIR]/fuchsia-fuchsia/manifests/third_party/MODULE.bazel:luci-go",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update bazel vendor dir",
            [
                "[START_DIR]/fuchsia-fuchsia/build/bazel/scripts/update_no_workspace_bazel_vendor_dir.py",
                "--bazel",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update bazel vendor dir",
            [
                "--repo-root",
                "[START_DIR]/fuchsia-fuchsia",
                "--repo=@@+third_party+luci-go",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update README.fuchsia",
            [
                "URL: https://chromium.googlesource.com/infra/luci/luci-go\n"
                "Revision: upstream456"
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "git commit",
            [re.compile(rf"Rolled-Repo: {re.escape(LUCI_GO_REMOTE)}")],
        )
        + api.post_process(post_process.StepCommandContains, "git add", ["--all"])
        + api.post_process(
            post_process.StepCommandContains,
            "git push",
            [re.compile(r"HEAD:refs/for/refs/heads/releases/f34%")],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Tryjob on a pending CL in the rolled repo resolves and pins the patchset ref,
    # even when recipe_wrapper also sets gitiles_commit to the base branch HEAD.
    tryjob_build = api.buildbucket.try_build_message(
        project="fuchsia",
        git_repo=LUCI_GO_REMOTE,
        change_number=98765,
        patch_set=3,
    )
    tryjob_build.input.gitiles_commit.host = "fuchsia.googlesource.com"
    tryjob_build.input.gitiles_commit.project = "third_party/luci-go"
    tryjob_build.input.gitiles_commit.ref = "refs/heads/main"
    tryjob_build.input.gitiles_commit.id = OLD_REV
    yield (
        api.test("tryjob_on_rolled_repo_cl")
        + api.buildbucket.build(tryjob_build)
        + properties()
        + module_pin(LUCI_GO_REMOTE, OLD_REV)
        + api.git.get_remote_ref("resolve CL 98765/3", CL_REV)
        + api.gitiles.log("log luci-go", "A", n=1)
        + api.auto_roller.dry_run_success()
        + api.post_process(
            post_process.StepCommandEquals,
            "resolve CL 98765/3",
            ["git", "ls-remote", LUCI_GO_REMOTE, "refs/changes/65/98765/3"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update module pin",
            [f'set commit "{CL_REV}"'],
        )
        + api.post_process(post_process.MustRun, "check for completion")
        + api.post_process(post_process.DropExpectation)
    )

    # SSO destination and source remotes, custom module_file/vendor_script, no README.
    yield (
        test("sso_and_custom_paths")
        + properties(
            remote="sso://turquoise-internal/vendor/google",
            name="foo",
            module_file="custom/MODULE.bazel",
            vendor_script="scripts/update_no_workspace_bazel_vendor_dir.py",
        )
        + module_pin(
            "sso://turquoise-internal/third_party/foo", OLD_REV, repo_name="foo"
        )
        + api.git.get_remote_branch_head("git ls-remote", NEW_REV)
        + api.gitiles.log("log foo", "A", n=1)
        + api.auto_roller.success()
        + api.post_process(
            post_process.MustRun, "git insteadof sso://turquoise-internal"
        )
        + api.post_process(
            post_process.StepCommandContains,
            "git ls-remote",
            [
                "https://turquoise-internal.googlesource.com/third_party/foo",
                "refs/heads/main",
            ],
        )
        + api.post_process(post_process.DoesNotRun, "read README.fuchsia")
        + api.post_process(
            post_process.StepCommandContains,
            "update bazel vendor dir",
            [
                "[START_DIR]/turquoise-internal-vendor-google/scripts/update_no_workspace_bazel_vendor_dir.py",
                "--bazel",
            ],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # No-op pin exits early without modifying MODULE.bazel.
    yield (
        test("noop", revision=OLD_REV)
        + properties()
        + module_pin(LUCI_GO_REMOTE, OLD_REV)
        + api.post_process(post_process.MustRun, "nothing to roll")
        + api.post_process(post_process.DoesNotRun, "update module pin")
        + api.post_process(post_process.DropExpectation)
    )

    # Missing attribute on MODULE.bazel target fails fast.
    yield (
        test("missing_module_attribute", status="FAILURE")
        + properties()
        + api.step_data(
            "read module pin for luci-go",
            stdout=api.json.output(
                {
                    "records": [
                        {
                            "fields": [
                                {"error": "MISSING"},
                                {"text": OLD_REV},
                            ]
                        }
                    ]
                }
            ),
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            r"expected 'remote' and 'commit' on manifests/third_party/MODULE\.bazel:luci-go",
        )
        + api.post_process(post_process.DropExpectation)
    )
