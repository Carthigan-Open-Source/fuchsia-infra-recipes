# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for rolling Fuchsia layers into upper layers."""

import functools
from urllib.parse import urlparse

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.recipes.fuchsia.fuchsia_roller import InputProperties

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/git",
    "fuchsia/git_roll_util",
    "fuchsia/gitiles",
    "fuchsia/jiri",
    "fuchsia/roll_commit_message",
    "fuchsia/sso",
    "recipe_engine/context",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


# This recipe has two 'modes' of operation: production and dry-run. Which mode
# of execution should be used is dictated by the 'dry_run' property.
#
# The purpose of dry-run mode is to test the auto-roller end-to-end. This is
# useful because now we can have an auto-roller in staging, and we can block
# updates behind 'dry_run' as a sort of feature gate. It is passed to
# api.auto_roller.attempt_roll() which handles committing changes.
def RunSteps(api, props):
    with api.context(infra_steps=True):
        if props.roll_options.roller_owners:
            api.step.empty(
                "owners", step_text=", ".join(props.roll_options.roller_owners)
            )

    checkout_root = api.checkout.with_options(
        manifest=props.manifest,
        remote=props.remote,
        project=props.project,
        # Ignore the build input; we should always check out the manifest
        # repository at HEAD before updating the manifest to reduce the
        # likelihood of merge conflicts.
        build_input=build_pb2.Build.Input(),
        fetch_packages=False,
    )
    project_path = api.path.abs_to_path(
        api.checkout.project(props.project, checkout_root=checkout_root)["path"]
    )
    element_type = props.element_type or "project"

    with api.context(cwd=project_path):
        # Read the remote URL of the repo we're rolling from.
        origin_manifest_element = api.jiri.read_manifest_element(
            manifest=props.import_in,
            element_type=element_type,
            element_name=props.import_from,
        )

    roll_from_repo = origin_manifest_element.get("remote")
    if not roll_from_repo:
        raise api.step.StepFailure("manifest element missing 'remote' field")

    roll_from_repo = api.sso.sso_to_https(roll_from_repo)

    old_rev = origin_manifest_element["revision"]
    new_rev = api.git_roll_util.resolve_new_revision(roll_from_repo, props.default_ref)
    assert new_rev, "failed to resolve commit to roll"

    # git_roll_util.get_roll() resolves the Gerrit host from the remote if
    # the Gerrit host is None.
    origin_gerrit_host = None
    if origin_gerrit_host := origin_manifest_element.get("gerrithost"):
        origin_gerrit_host = urlparse(origin_gerrit_host).netloc
        assert (
            origin_gerrit_host
        ), f"gerrithost returned by jiri is not valid for project: {origin_manifest_element!r}"

    if old_rev == new_rev:
        api.step.empty("nothing to roll", step_text="manifest up-to-date")
        return api.auto_roller.nothing_to_roll()

    roll = api.git_roll_util.get_roll(
        repo_url=roll_from_repo,
        repo_short_name=props.import_from,
        old_rev=old_rev,
        new_rev=new_rev,
        gerrit_host=origin_gerrit_host,
    )

    pres = api.step.empty("roll output properties").presentation
    pres.properties[f"{props.import_in}[{props.import_from}]"] = roll.output_property()

    # For force-submit rolls, create a separate CL for each commit to roll. This
    # makes blamelists and dashboards more consistent and easier to read.
    #
    # We set a cap on the number of separate roll CLs to limit the risk of
    # Gerrit upload timeouts and other failure modes that might result from
    # trying to operate on too many CLs at a time.
    if props.roll_options.force_submit and len(roll.commits) < 25:
        rolls = roll.split()
    else:
        rolls = [roll]
    del roll

    if element_type == "project":
        edit_manifest_kwarg = "projects"
    elif element_type == "import":
        edit_manifest_kwarg = "imports"
    else:  # pragma: nocover
        raise ValueError(f"invalid element_type {element_type!r}")

    def commit_edit(roll):
        with api.step.nest(f"roll {roll.new_revision}"), api.context(cwd=project_path):
            kwargs = {edit_manifest_kwarg: {props.import_from: roll.new_revision}}
            api.jiri.edit_manifest(props.import_in, **kwargs)

        author_override = api.git_roll_util.get_author_override(roll)
        commit_message = api.roll_commit_message.format(
            roll,
            commit_divider=props.commit_divider,
            send_comment=props.send_comment,
        )
        return commit_message, author_override

    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=project_path,
        edits=[functools.partial(commit_edit, roll) for roll in rolls],
        raise_on_failure=False,
    )

    return api.auto_roller.raw_result(change)


def GenTests(api):
    DEFAULT_NEW_REV = "fc4dc762688d2263b254208f444f5c0a4b91bc07"

    def properties(dry_run=False, force_submit=False, **kwargs):
        props = dict(
            project="integration",
            manifest="minimal",
            remote="https://fuchsia.googlesource.com/integration",
            import_in="stem",
            import_from="fuchsia",
            default_ref="refs/heads/main",
            send_comment=True,
            roll_options=api.auto_roller.Options(
                remote="https://fuchsia.googlesource.com/integration",
                roller_owners=["nobody@google.com", "noreply@google.com"],
                dry_run=dry_run,
                force_submit=force_submit,
            ),
            element_type="project",
        )
        props.update(**kwargs)
        return api.properties(**props)

    def test(name, **kwargs):
        kwargs.setdefault("revision", DEFAULT_NEW_REV)
        return api.buildbucket_util.test(name, **kwargs)

    def read_manifest_element(output):
        return api.jiri.read_manifest_element(
            element_name="fuchsia",
            test_output=output,
        )

    # # If available, we should always roll to the commit that triggered this build.
    yield (
        test("resolve_revision_from_bb_input")
        + properties()
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
            }
        )
        + api.gitiles.log("log fuchsia", "A", add_change_id=True)
        + api.auto_roller.success()
    )

    # # If there is no buildbucket input, fall back to using gitiles to resolve
    # # HEAD.
    yield (
        api.test("resolve_revision_from_gitiles")
        + properties()
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
            }
        )
        # We should fall back to using gitiles to resolve the revision.
        + api.git.get_remote_branch_head("git ls-remote", DEFAULT_NEW_REV)
        + api.gitiles.log("log fuchsia", "A", add_change_id=True)
        + api.auto_roller.success()
    )

    # Test when the project to roll from is missing a 'remote' manifest attribute.
    yield (
        test("missing_manifest_project_remote", status="FAILURE")
        + properties()
        + read_manifest_element({"revision": "123abc"})
    )

    yield (
        test("successful_project_roll")
        + properties()
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
            }
        )
        + api.gitiles.log("log fuchsia", "A", n=2, add_change_id=True)
        + api.auto_roller.success()
    )

    # Test a successful single-commit roll.
    yield (
        test("single_commit")
        + properties(commit_divider="BEGIN_FOOTER")
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "gerrithost": "https://origin-host-review.googlesource.com",
                "revision": "123abc",
            }
        )
        + api.gitiles.log(
            "log fuchsia",
            "A",
            n=1,
            add_change_id=True,
            extra_footers={
                "Reviewed-by": "reviewer@foo.com",
                "Reviewed-on": "https://fuchsia-review.googlesource.com/fuchsia",
                "Tested-by": "tester@foo.com",
                "Signed-off-by": "signer@foo.com",
                "CC": "watcher@foo.com",
                "Commit-Queue": "committer@foo.com",
                "Testability-Review": "reviewer@foo.com",
                "API-Review": "reviewer@foo.com",
                "Bug": "12345",
                "Fixed": "12345",
                # This line should be handled as if it's part of the quoted
                # original commit message for a (double) revert/reland.
                "> > Fixed": "456",
            },
        )
        + api.auto_roller.success()
    )

    # The roller should not break if the committer email is invalid.
    yield (
        test("single_commit_invalid_email")
        + properties(commit_divider="BEGIN_FOOTER")
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "gerrithost": "https://origin-host-review.googlesource.com",
                "revision": "123abc",
            }
        )
        + api.gitiles.log(
            "log fuchsia",
            "A",
            n=1,
            # Email is invalid - contains multiple @ signs.
            committer_email="invalid@invalid@invalid.com",
            add_change_id=True,
        )
        + api.auto_roller.success()
    )

    yield (
        test("multi_commit_roll")
        + properties(force_submit=True)
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
            }
        )
        + api.gitiles.log("log fuchsia", "A", n=3, add_change_id=True)
    )

    # Test a successful roll of fuchsia into integration.
    yield (
        test("roll_from_non_https_remote")
        + properties()
        + read_manifest_element(
            {
                "remote": "sso://fuchsia/fuchsia",
                "gerrithost": "https://fuchsia-review.googlesource.com",
                "revision": "123abc",
            }
        )
        + api.gitiles.log("log fuchsia", "A", n=2, add_change_id=True)
        + api.auto_roller.success()
    )

    # Test a no-op roll of fuchsia into integration (fuchsia is already pinned
    # to the target revision). The recipe should exit early without attempting
    # a roll.
    yield (
        test("fuchsia_noop", revision=DEFAULT_NEW_REV)
        + properties()
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": DEFAULT_NEW_REV,
            },
        )
    )

    # Test a dry-run of the auto-roller for rolling fuchsia into integration. We
    # substitute in mock data for the first check that the CQ dry-run completed
    # by unsetting the CQ label to indicate that the CQ dry-run finished.
    yield (
        test("fuchsia_dry_run")
        + properties(dry_run=True, element_type="import")
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
            }
        )
        + api.gitiles.log("log fuchsia", "A", add_change_id=True)
        + api.auto_roller.dry_run_success()
    )

    # If the currently pinned revision and HEAD are not equal, but the gitiles
    # log between them is empty, that probably means that the currently pinned
    # revision is actually *ahead* of HEAD, according to `gitiles log`. This
    # sometimes happens, possibly due to GoB synchronization issues, and we
    # should fail instead of rolling backwards.
    yield (
        test("backwards_roll", revision="oldhash", status="INFRA_FAILURE")
        + properties()
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "newhash",
            }
        )
        + api.gitiles.log("log fuchsia", "A", n=0)
    )
