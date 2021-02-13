# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from google.protobuf import json_format

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

from PB.infra.fuchsia import Fuchsia

DEPS = [
    "fuchsia/checkout",
    "fuchsia/jiri",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/raw_io",
]

PROPERTIES = {
    "project": Property(
        kind=str,
        help="The name of that jiri should assign to the project",
        default="garnet",
    ),
    "remote": Property(
        kind=str,
        help="The remote URL of the manifest repo",
        default="https://fuchsia.googlesource.com/manifest",
    ),
    "manifest": Property(
        kind=str,
        help="The name of the manifest to import from the integration repo",
        default="minimal",
    ),
    "is_release_version": Property(
        kind=bool, help="Whether or not checkout is a release version", default=False
    ),
    "attributes": Property(
        kind=List(str),
        help="Attributes corresponding to optional packages or projects to checkout",
        default=(),
    ),
}


def RunSteps(api, project, remote, manifest, is_release_version, attributes):
    checkout_spec = Fuchsia.Checkout(
        project=project,
        remote=remote,
        manifest=manifest,
        is_release_version=is_release_version,
        attributes=attributes,
    )
    checkout = api.checkout.from_spec(checkout_spec)
    assert checkout.root_dir
    assert checkout.snapshot_file
    checkout.integration_revision  # pylint: disable=pointless-statement
    checkout.release_version  # pylint: disable=pointless-statement
    checkout.changed_files(api.buildbucket.build.input)
    checkout.upload_results("artifact_gcs_bucket")


def GenTests(api):
    source_info = [
        {
            "name": "integration",
            "remote": "https://fuchsia.googlesource.com/integration",
            "revision": "a491082dc1b632bbcd60ba3618d20b503c2de738",
            "relativePath": "integration",
        },
    ]
    yield api.checkout.test(
        "default", source_info=source_info,
    )
    yield api.checkout.test(
        "global_integration_tryjob",
        properties=dict(project="integration"),
        source_info=source_info,
    )
    yield api.checkout.test(
        "global_integration_tryjob_bad_cipd_change",
        status="failure",
        properties=dict(project="integration"),
    ) + api.step_data(
        "checkout.jiri run-hooks",
        retcode=api.jiri.EnsureFileVerificationError.EXIT_CODE,
    )

    yield api.checkout.test(
        "global_integration_ci",
        properties=dict(project="integration", bucket="global"),
        source_info=source_info,
    ) + api.buildbucket.ci_build(
        git_repo="https://fuchsia.googlesource.com/integration"
    )

    yield api.checkout.test(
        "global_integration_release_ci",
        tryjob=False,
        properties=dict(
            project="integration",
            bucket="global",
            is_release_version=True,
            attributes=["attr1", "attr2"],
        ),
        source_info=source_info,
    ) + api.buildbucket.ci_build(
        git_repo="https://fuchsia.googlesource.com/integration"
    ) + api.step_data(
        "checkout.git describe", api.raw_io.stream_output("releases/0.20190603.0.1")
    )

    yield api.checkout.test(
        "global_integration_release_ci_invalid_tag",
        status="failure",
        tryjob=False,
        properties=dict(
            project="integration", bucket="global", is_release_version=True,
        ),
        source_info=source_info,
    ) + api.buildbucket.ci_build(
        git_repo="https://fuchsia.googlesource.com/integration"
    ) + api.step_data(
        "checkout.git describe", api.raw_io.stream_output("invalidtag")
    )

    yield api.checkout.test(
        "local_integration_tryjob",
        properties=dict(project="garnet"),
        source_info=source_info,
    )

    yield api.checkout.test(
        "local_integration_tryjob_patch_failure",
        status="failure",
        properties=dict(project="garnet"),
    ) + api.step_data("checkout.jiri patch", retcode=1)

    yield api.checkout.test(
        "local_integration_tryjob_patch_rebase_failure",
        status="failure",
        properties=dict(project="garnet"),
    ) + api.step_data("checkout.jiri patch", retcode=api.jiri.RebaseError.EXIT_CODE)

    yield api.checkout.test(
        "local_integration_tryjob_patch_no_such_project",
        status="failure",
        properties=dict(project="garnet"),
    ) + api.step_data(
        "checkout.jiri patch", retcode=api.jiri.NoSuchProjectError.EXIT_CODE
    )

    yield api.checkout.test(
        "local_integration_ci", tryjob=False, source_info=source_info,
    ) + api.buildbucket.ci_build(git_repo="https://fuchsia.googlesource.com/not-garnet")

    yield api.checkout.test(
        "tryjob_with_patchfile",
        properties=dict(project="garnet"),
        source_info=source_info,
        patchfile=[
            {
                "ref": "refs/changes/cc/aabbcc/1",
                "host": "example-review.googlesource.com",
                "project": "not_garnet",
            }
        ],
    )

    yield api.checkout.test(
        "fail_to_patch_over_gerrit_change",
        status="failure",
        properties=dict(project="garnet"),
        patchfile=[
            {
                "ref": "refs/changes/cc/aabbcc/1",
                "host": "fuchsia-review.googlesource.com",
                "project": "garnet",
            }
        ],
    )

    yield api.checkout.test(
        "fail_to_patch_same_project_many_times",
        status="failure",
        properties=dict(project="garnet"),
        patchfile=[
            {
                "ref": "refs/changes/cc/aabbcc/1",
                "host": "fuchsia-review.googlesource.com",
                "project": "zircon",
            },
            {
                "ref": "refs/changes/ff/ddeeff/2",
                "host": "fuchsia-review.googlesource.com",
                "project": "zircon",
            },
        ],
    )

    yield api.checkout.test(
        "when_patchfile_host_has_protocol",
        properties=dict(project="garnet"),
        source_info=source_info,
        patchfile=[
            {
                "ref": "refs/changes/cc/aabbcc/1",
                "host": "https://fuchsia-review.googlesource.com",
                "project": "zircon",
            }
        ],
    )

    yield api.checkout.test(
        "should_ignore_patches_for_non_dependant_projects",
        properties=dict(project="zircon"),
        source_info=source_info,
        patchfile=[
            {
                "ref": "refs/changes/cc/aabbcc/1",
                "host": "https://fuchsia-review.googlesource.com",
                "project": "topaz",
                # TODO(tonglisayhi): Figure out a way to inject this step_data with
                # whatever nesting this step is
            }
        ],
    ) + api.step_data("checkout.jiri project", api.json.output([]))

    yield api.checkout.test(
        "should_ignore_recipe_changes",
        properties=dict(project="infra/recipes"),
        source_info=source_info,
    ) + api.step_data("get changed files.jiri project", api.json.output([]))

    yield api.checkout.test(
        "sso_manifest_remote",
        properties=dict(remote="sso://manifest-host/manifest"),
        source_info=source_info,
    ) + api.buildbucket.ci_build(git_repo="https://fuchsia.googlesource.com/not-garnet")

    yield api.checkout.test(
        "subbuild_from_spec",
        properties={
            "spec_msg": json_format.MessageToJson(
                Fuchsia(
                    checkout=Fuchsia.Checkout(
                        project="integration",
                        manifest="minimal",
                        remote="https://fuchsia.googlesource.com/manifest",
                    )
                )
            ),
        },
        source_info=source_info,
    )

    yield api.checkout.test(
        "use_gitiles_commit_from_properties",
        tryjob=False,
        properties={
            "checkout.buildset": "commit/gitiles/fuchsia.googlesource.com/foo/+/deadbeef",
        },
        source_info=source_info,
    )

    yield api.checkout.test(
        "incremental_build_checkout",
        tryjob=False,
        properties={
            "checkout.buildset": "commit/gitiles/fuchsia.googlesource.com/foo/+/deadbeef",
            "experimental.incremental_build": True,
        },
        source_info=source_info,
    )
