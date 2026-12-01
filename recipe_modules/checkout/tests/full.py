# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from google.protobuf import json_format as jsonpb, struct_pb2

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipe_modules.fuchsia.checkout.tests.full import InputProperties
from PB.recipes.fuchsia.fuchsia.spec import Fuchsia

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    git as git_module,
    release as release_module,
)
from RECIPE_MODULES.recipe_engine import (
    assertions as assertions_module,
    buildbucket as buildbucket_module,
    file as file_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    assertions: assertions_module.API
    buildbucket: buildbucket_module.API
    checkout: checkout_module.API
    path: path_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    git: git_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    release: release_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
    // The name of the project.
    string project = 1;

    // The remote URL of the manifest repo.
    string remote = 2;

    // The name of the manifest to import from the integration repo.
    string manifest = 3;

    // Whether or not checkout is a release version.
    bool is_release_version = 4;

    // Attributes corresponding to optional packages or projects to checkout.
    repeated string attributes = 5;

    // Whether to restore an old checkout from the cache.
    bool use_incremental_cache = 6;

    // Whether to allow skipping the patch if the project doesn't exist.
    bool allow_skipping_patch = 7;

    // The manifest revision to set in the input properties.
    string base_manifest_revision = 8;

    // Whether to rebase patch on top of HEAD.
    bool do_not_rebase_patch = 9;

    // Classification of cache disk.
    string cache_type = 10;

    // Whether to call resolve_base_manifest_revision before checkout.
    bool resolve_base_manifest_revision = 11;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    project = props.project or "integration"
    remote = props.remote or "https://fuchsia.googlesource.com/integration"
    manifest = props.manifest or "minimal"

    if props.base_manifest_revision:
        api.buildbucket.build.input.properties["base_manifest_revision"] = (
            props.base_manifest_revision
        )

    checkout_spec = Fuchsia.Checkout(
        project=project,
        remote=remote,
        manifest=manifest,
        is_release_version=props.is_release_version,
        attributes=props.attributes,
        allow_skipping_patch=props.allow_skipping_patch,
        do_not_rebase_patch=props.do_not_rebase_patch,
    )
    resolved_base_manifest_revision = None
    if props.resolve_base_manifest_revision:
        resolved_base_manifest_revision = api.checkout.resolve_base_manifest_revision(
            remote=remote
        )

    checkout = api.checkout.from_spec(
        checkout_spec,
        use_incremental_cache=props.use_incremental_cache,
        cache_type=props.cache_type or None,
        base_manifest_revision=resolved_base_manifest_revision,
    )

    assert checkout.root_dir
    assert checkout.snapshot_file
    # Allow pointless statements.
    # ruff: noqa: B018
    checkout.resultdb_sources
    checkout.contains_integration_patch
    checkout.integration_base_revision
    checkout.corresponding_internal_integration_revision
    checkout.release_branch
    checkout.release_version
    checkout.remote
    checkout.list_files()
    checkout.changed_files(base=None)
    checkout.upload_results("artifact_gcs_bucket")
    checkout.check_clean()
    checkout.cache_type
    checkout.cache_commit_distance

    # Checkouts should not be allowed to be rooted in start_dir.
    with api.assertions.assertRaises(ValueError):
        api.checkout.with_options(
            manifest=manifest, remote=remote, path=api.path.start_dir
        )

    # manifest and remote are required.
    with api.assertions.assertRaises(AssertionError):
        api.checkout.with_options(manifest="", remote="")


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (api.buildbucket_util.test("default", tryjob=True))

    yield (
        api.buildbucket_util.test(
            "global_integration_commit_with_change",
            tryjob=True,
            revision="base-revision",
            repo="integration",
        )
        + api.properties(
            **{
                "$fuchsia/checkout": {
                    "respect_gitiles_commit_with_gerrit_change": True,
                    "cherry_pick_patches": True,
                }
            }
        )
    )

    yield (
        api.buildbucket_util.test(
            "global_integration_tryjob", tryjob=True, repo="integration"
        )
        + api.step_data(
            "checkout.get commit msg",
            api.raw_io.stream_output_text(
                "Test message\n\nCr-Commit-Position: refs/heads/main@{#123}\n"
            ),
        )
    )

    yield (
        api.buildbucket_util.test(
            "smart_integration_tryjob_on_integration_patch",
            tryjob=True,
            repo="integration",
            properties=jsonpb.ParseDict(
                {
                    "recipes_integration_ref_mapping": {
                        "refs/heads/original": "refs/heads/mapped",
                    },
                },
                struct_pb2.Struct(),
            ),
        )
        + api.step_data(
            "checkout.get change details",
            api.json.output(
                {
                    "_number": 100,
                    "branch": "original",
                    "change_id": "Idc82d1483b4be8480aaa87bb48af8d03cfa45858",
                    "project": "fuchsia",
                    "current_revision": "d4e5f6",
                    "revisions": {
                        "d4e5f6": {
                            "_number": 7,
                            "ref": "refs/changes/00/100/7",
                            "commit": {
                                "message": "Test message\n\nChange-Id: Idc82d1483b4be8480aaa87bb48af8d03cfa45858\n"
                            },
                        },
                    },
                }
            ),
        )
    )

    yield (
        api.buildbucket_util.test(
            "changes_with_dependencies",
            tryjob=True,
            repo="integration",
        )
        + api.step_data(
            "checkout.get change details",
            api.json.output(
                {
                    "_number": 100,
                    "branch": "original",
                    "change_id": "Idc82d1483b4be8480aaa87bb48af8d03cfa45858",
                    "project": "fuchsia",
                    "current_revision": "d4e5f6",
                    "revisions": {
                        "d4e5f6": {
                            "_number": 7,
                            "ref": "refs/changes/00/100/7",
                            "commit": {
                                "message": "Test message\n\nDepends-on: Iea57d1483b4be8480aaa87bb48af8d03cfa45858\nChange-Id: Idc82d1483b4be8480aaa87bb48af8d03cfa45858\n"
                            },
                        },
                    },
                }
            ),
        )
    )

    yield (
        api.buildbucket_util.test(
            "changes_with_dependencies_also_in_parents",
            tryjob=True,
            repo="integration",
        )
        + api.step_data(
            "checkout.get change details",
            api.json.output(
                {
                    "_number": 100,
                    "branch": "original",
                    "change_id": "Idc82d1483b4be8480aaa87bb48af8d03cfa45858",
                    "project": "fuchsia",
                    "current_revision": "d4e5f6",
                    "revisions": {
                        "d4e5f6": {
                            "_number": 7,
                            "ref": "refs/changes/00/100/7",
                            "commit": {
                                "message": "Test message\n\nChange-Id: Idc82d1483b4be8480aaa87bb48af8d03cfa45858\n",
                                "parents": [{"commit": "abcdef"}],
                            },
                        },
                    },
                }
            ),
        )
        + api.step_data(
            "checkout.fetch unsubmitted parent changes",
            api.json.output(
                {
                    "changes": [
                        {
                            "_number": 100,
                            "branch": "original",
                            "change_id": "Idc82d1483b4be8480aaa87bb48af8d03cfa45858",
                            "project": "fuchsia",
                            "current_revision": "d4e5f6",
                            "revisions": {
                                "d4e5f6": {
                                    "_number": 7,
                                    "ref": "refs/changes/00/100/7",
                                    "commit": {
                                        "message": "Test message\n\nChange-Id: Idc82d1483b4be8480aaa87bb48af8d03cfa45858\n",
                                        "parents": [{"commit": "abcdef"}],
                                    },
                                },
                            },
                        },
                        {
                            "_number": 101,
                            "branch": "original",
                            "change_id": "Idc82d1483b4be8480aaa87bb48af8d03cfa45859",
                            "project": "fuchsia",
                            "current_revision": "abcdef",
                            "revisions": {
                                "abcdef": {
                                    "_number": 7,
                                    "ref": "refs/changes/00/101/7",
                                    "commit": {
                                        "message": "Test message\n\nChange-Id: Idc82d1483b4be8480aaa87bb48af8d03cfa45859\n",
                                        "parents": [{"commit": "abcdeg"}],
                                    },
                                },
                            },
                        },
                        {
                            "_number": 102,
                            "branch": "original",
                            "change_id": "Idc82d1483b4be8480aaa87bb48af8d03cfa45860",
                            "project": "fuchsia",
                            "current_revision": "abcdeg",
                            "revisions": {
                                "abcdeg": {
                                    "_number": 7,
                                    "ref": "refs/changes/00/102/7",
                                    "commit": {
                                        "message": "Test message\n\nDepends-on: Iea57d1483b4be8480aaa87bb48af8d03cfa45857\nChange-Id: Idc82d1483b4be8480aaa87bb48af8d03cfa45860\n"
                                    },
                                },
                            },
                        },
                    ],
                }
            ),
        )
    )

    # The current patchset may not immediately be queryable in Gerrit if it was
    # recently uploaded, due to replication delays. If it's not included in the
    # change details, we should retry until it is included.
    yield (
        api.buildbucket_util.test("gerrit_replication_delay", tryjob=True, patch_set=2)
        + api.step_data(
            "checkout.get change details",
            api.json.output(
                {
                    "_number": 100,
                    "branch": "main",
                    "change_id": "Idc82d1483b4be8480aaa87bb48af8d03cfa45858",
                    "project": "fuchsia",
                    "current_revision": "d4e5f6",
                    "revisions": {
                        "d4e5f6": {
                            "_number": 1,
                            "ref": "refs/changes/00/100/1",
                            "commit": {
                                "message": "Test message\n\nChange-Id: Idc82d1483b4be8480aaa87bb48af8d03cfa45858\n"
                            },
                        },
                    },
                }
            ),
        )
        + api.step_data(
            "checkout.get change details (2)",
            api.json.output(
                {
                    "_number": 100,
                    "branch": "main",
                    "change_id": "Idc82d1483b4be8480aaa87bb48af8d03cfa45858",
                    "project": "fuchsia",
                    "current_revision": "a1b2c3",
                    "revisions": {
                        "d4e5f6": {"_number": 1, "ref": "refs/changes/00/100/1"},
                        "a1b2c3": {
                            "_number": 2,
                            "ref": "refs/changes/00/100/2",
                            "commit": {
                                "message": "Test message\n\nChange-Id: Idc82d1483b4be8480aaa87bb48af8d03cfa45858\n"
                            },
                        },
                    },
                }
            ),
        )
    )

    yield (
        api.buildbucket_util.test(
            "global_integration_release_ci",
            tryjob=False,
            repo="integration",
            git_ref="refs/heads/releases/foo",
        )
        + api.properties(
            InputProperties(
                is_release_version=True,
                attributes=["attr1", "attr2"],
            )
        )
        + api.release.ref_to_release_version(
            "releases/0.20190603.0.1",
            nesting="checkout.resolve release version",
        )
    )

    yield (
        api.buildbucket_util.test(
            "global_integration_release_ci_invalid_branch",
            tryjob=False,
            repo="integration",
            git_ref="refs/heads/NOT-A-RELEASE-BRANCH",
        )
        + api.properties(InputProperties(is_release_version=True))
        + api.release.ref_to_release_version(
            "releases/0.20190603.0.1",
            nesting="checkout.resolve release version",
        )
    )

    # Test handling of the release branch resolution when the triggering
    # `git_ref` is a tag rather than a branch name.
    yield (
        api.buildbucket_util.test(
            "release_version_non_branch_ref",
            tryjob=False,
            repo="integration",
            git_ref="refs/tags/1.2.3.4",
        )
        + api.properties(InputProperties(is_release_version=True))
        + api.git.branch(
            "checkout.resolve release branch.list branches containing commit",
            # Only release branches are counted.
            ["jiri/head", "releases/f20"],
            remotes=True,
        )
    )
    yield (
        api.buildbucket_util.test(
            "release_version_non_branch_ref_no_branches",
            tryjob=False,
            repo="integration",
            git_ref="refs/tags/1.2.3.4",
        )
        + api.properties(InputProperties(is_release_version=True))
        + api.git.branch(
            "checkout.resolve release branch.list branches containing commit",
            # Cover the codepath where the commit is not on a branch.
            [],
            remotes=True,
        )
    )
    yield (
        api.buildbucket_util.test(
            "release_version_non_branch_ref_multiple_branches",
            tryjob=False,
            repo="integration",
            git_ref="refs/tags/1.2.3.4",
        )
        + api.properties(InputProperties(is_release_version=True))
        + api.git.branch(
            "checkout.resolve release branch.list branches containing commit",
            # Cover the codepath where the commit is on multiple branches.
            ["releases/f20", "releases/f21"],
            remotes=True,
        )
    )

    yield (
        api.buildbucket_util.test(
            "local_integration_tryjob_patch_no_such_project",
            tryjob=True,
            repo="fuchsia",
            status="FAILURE",
        )
        + api.step_data("checkout.jiri project", api.json.output([]))
    )

    yield (
        api.buildbucket_util.test(
            "local_integration_ci",
            tryjob=False,
            repo="not-fuchsia",
        )
        + api.properties(InputProperties(base_manifest_revision="base_revision"))
        + api.step_data(
            "checkout.get commit msg",
            api.raw_io.stream_output_text(
                "Test message\n\nCr-Commit-Position: invalid_position\n"
            ),
        )
    )

    yield (
        api.buildbucket_util.test("with_package_overrides", tryjob=True)
        + api.step_data(
            "checkout.read package overrides",
            api.file.read_json({"path/to/package": "abcdef"}),
        )
    )

    # We want to be able to run tryjobs on integration CLs to test property
    # changes, which take effect via recipe_wrapper even when the integration
    # repo isn't included in the checkout.
    yield (
        api.buildbucket_util.test(
            "ignore_patch_for_nonexistent_integration_project",
            tryjob=True,
            repo="integration",
        )
        + api.step_data("checkout.jiri project", api.json.output([]))
        + api.post_process(post_process.MustRun, "checkout.skipping patch")
    )

    yield (
        api.buildbucket_util.test(
            "should_ignore_recipe_changes",
            tryjob=True,
            repo="infra/recipes",
        )
        + api.step_data("checkout.jiri project", api.json.output([]))
        + api.post_process(post_process.MustRun, "checkout.skipping patch")
    )

    yield (
        api.buildbucket_util.test("sso_manifest_remote", repo="not-fuchsia")
        + api.properties(InputProperties(remote="sso://manifest-host/manifest"))
    )

    yield (
        api.buildbucket_util.test("use_gitiles_commit_from_properties", tryjob=False)
        + api.properties(
            **{
                "$fuchsia/checkout": {
                    "gitiles_commit": jsonpb.MessageToDict(
                        common_pb2.GitilesCommit(
                            host="fuchsia.googlesource.com",
                            project="foo",
                            id="deadbeef",
                        )
                    )
                }
            }
        )
    )

    yield (
        api.buildbucket_util.test("use_incremental_cache", tryjob=False)
        + api.properties(InputProperties(use_incremental_cache=True))
    )

    yield (
        api.buildbucket_util.test("use_incremental_cache_miss", tryjob=False)
        + api.properties(InputProperties(use_incremental_cache=True))
        + api.step_data(
            "checkout.get cached revision", api.raw_io.stream_output_text("")
        )
    )

    # No gerrit_changes or gitiles_commit.
    yield api.test("empty_build_input")

    yield (
        api.buildbucket_util.test(
            "changes_with_cherry_picked_dependencies",
            tryjob=True,
            repo="integration",
        )
        + api.step_data(
            "checkout.get change details",
            api.json.output(
                {
                    "_number": 100,
                    "branch": "original",
                    "change_id": "Idc82d1483b4be8480aaa87bb48af8d03cfa45858",
                    "project": "some-project",
                    "current_revision": "d4e5f6",
                    "revisions": {
                        "d4e5f6": {
                            "_number": 7,
                            "ref": "refs/changes/00/100/7",
                            "commit": {
                                "message": "Test message\n\nDepends-on: Iea57d1483b4be8480aaa87bb48af8d03cfa45858\nChange-Id: Idc82d1483b4be8480aaa87bb48af8d03cfa45858\n"
                            },
                        },
                    },
                }
            ),
        )
        + api.step_data(
            "checkout.get dependency status for fuchsia:Iea57d1483b4be8480aaa87bb48af8d03cfa45858",
            api.json.output(
                [
                    {
                        "_number": 101,
                        "branch": "original",
                        "change_id": "Iea57d1483b4be8480aaa87bb48af8d03cfa45858",
                        "project": "fuchsia",
                        "current_revision": "g7h8i9",
                        "revisions": {
                            "g7h8i9": {
                                "_number": 9,
                                "ref": "refs/changes/00/101/9",
                                "commit": {
                                    "message": "Test message\n\nChange-Id: Iea57d1483b4be8480aaa87bb48af8d03cfa45858"
                                },
                                "uploader": {"email": "nobody@google.com"},
                            },
                        },
                    },
                    {
                        "_number": 102,
                        "branch": "releases/f20",
                        "change_id": "Iea57d1483b4be8480aaa87bb48af8d03cfa45858",
                        "project": "fuchsia",
                        "current_revision": "a1b2c3",
                        "revisions": {
                            "a1b2c3": {
                                "_number": 1,
                                "ref": "refs/changes/00/102/1",
                                "commit": {
                                    "message": "Test message\n\nChange-Id: Iea57d1483b4be8480aaa87bb48af8d03cfa45858"
                                },
                            },
                        },
                    },
                ]
            ),
        )
        + api.step_data(
            "checkout.jiri project (2)",
            api.json.output([]),
        )
        + api.step_data(
            "checkout.jiri project (3)",
            api.json.output(
                [
                    {
                        "name": "project1",
                        "remote": "https://fuchsia.googlesource.com/some-project",
                        "path": "[START_DIR]/fuchsia/project1",
                    }
                ]
            ),
        )
    )

    dep_change_id = "Iea57d1483b4be8480aaa87bb48af8d03cfa45858"
    nested_dep_change_id = "I0000000000000000000000000000000000000001"

    def depends_on_test_data(
        *,
        uploader: str | None = None,
        code_review: Mapping[str, int] | None = None,
        nested_dep: bool = False,
    ) -> recipe_test_api.StepTestData:
        dep_msg = f"Test message\n\nChange-Id: {dep_change_id}"
        if nested_dep:
            dep_msg = (
                f"Test message\n\nDepends-on: {nested_dep_change_id}\n"
                f"Change-Id: {dep_change_id}"
            )
        revision: dict[str, Any] = {
            "_number": 9,
            "ref": "refs/changes/01/101/9",
            "commit": {"message": dep_msg},
        }
        if uploader:
            revision["uploader"] = {"email": uploader}

        labels: dict[str, Any] = {}
        if code_review is not None:
            labels["Code-Review"] = {
                "all": [
                    {"email": email, "value": value}
                    for email, value in code_review.items()
                ],
                "values": {
                    "-2": "This shall not be merged",
                    "-1": "I would prefer this is not merged as is",
                    " 0": "No score",
                    "+1": "Looks good to me, but someone else must approve",
                    "+2": "Looks good to me, approved",
                },
            }

        return api.step_data(
            "checkout.get change details",
            api.json.output(
                {
                    "_number": 100,
                    "branch": "main",
                    "change_id": "Idc82d1483b4be8480aaa87bb48af8d03cfa45858",
                    "project": "fuchsia",
                    "current_revision": "d4e5f6",
                    "revisions": {
                        "d4e5f6": {
                            "_number": 7,
                            "ref": "refs/changes/00/100/7",
                            "commit": {
                                "message": (
                                    f"Test message\n\nDepends-on: {dep_change_id}\n"
                                    "Change-Id: Idc82d1483b4be8480aaa87bb48af8d03cfa45858\n"
                                )
                            },
                        },
                    },
                }
            ),
        ) + api.step_data(
            f"checkout.get dependency status for fuchsia:{dep_change_id}",
            api.json.output(
                [
                    {
                        "_number": 101,
                        "branch": "main",
                        "change_id": dep_change_id,
                        "project": "fuchsia",
                        "current_revision": "g7h8i9",
                        "labels": labels,
                        "revisions": {"g7h8i9": revision},
                    }
                ]
            ),
        )

    yield (
        api.buildbucket_util.test(
            "depends_on_untrusted_uploader",
            tryjob=True,
            repo="integration",
            status="FAILURE",
        )
        + depends_on_test_data(uploader="evil@example.com", nested_dep=True)
        + api.post_process(post_process.StepFailure, "checkout.untrusted fuchsia:101")
        + api.post_process(
            post_process.DoesNotRun,
            f"checkout.get dependency status for fuchsia:{nested_dep_change_id}",
        )
        + api.post_process(post_process.DoesNotRun, "checkout.jiri patch")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "depends_on_untrusted_lookalike_domain",
            tryjob=True,
            repo="integration",
            status="FAILURE",
        )
        + depends_on_test_data(uploader="evil@google.com.example")
        + api.post_process(post_process.StepFailure, "checkout.untrusted fuchsia:101")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "depends_on_approved_by_googler",
            tryjob=True,
            repo="integration",
        )
        + depends_on_test_data(
            uploader="contributor@example.com",
            code_review={"reviewer@google.com": 2},
        )
        + api.post_process(post_process.DoesNotRun, "checkout.untrusted fuchsia:101")
        + api.post_process(post_process.MustRun, "checkout.jiri patch")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "depends_on_not_approved_by_googler",
            tryjob=True,
            repo="integration",
            status="FAILURE",
        )
        + depends_on_test_data(
            uploader="contributor@example.com",
            code_review={
                "reviewer@example.com": 2,
                "reviewer@google.com": 1,
            },
        )
        + api.post_process(post_process.StepFailure, "checkout.untrusted fuchsia:101")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "depends_on_trusted_service_account",
            tryjob=True,
            repo="integration",
        )
        + depends_on_test_data(
            uploader="third-party-roller@fuchsia-infra.iam.gserviceaccount.com",
        )
        + api.post_process(post_process.DoesNotRun, "checkout.untrusted fuchsia:101")
        + api.post_process(post_process.MustRun, "checkout.jiri patch")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "cache_commit_distance_zero",
            tryjob=True,
            repo="integration",
        )
        + api.properties(
            InputProperties(
                use_incremental_cache=True,
                base_manifest_revision="foobar",
            )
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "cache_commit_distance_failure",
            tryjob=True,
            repo="integration",
        )
        + api.properties(
            InputProperties(
                use_incremental_cache=True,
                base_manifest_revision="other_rev",
            )
        )
        + api.step_data("checkout.get cache commit distance", retcode=1)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "cache_type_snapshot_cold_mount",
            tryjob=True,
            repo="integration",
        )
        + api.properties(
            InputProperties(
                use_incremental_cache=True,
                cache_type="snapshot_cold_mount",
            )
        )
        + api.post_process(post_process.DropExpectation)
    )

    # A change on another host depends on a chain of two fuchsia changes. Each
    # patch must be fetched from its own remote and ref, and the workaround
    # branch must be created only once per project.
    first_fuchsia_dep_id = "I0000000000000000000000000000000000000201"
    second_fuchsia_dep_id = "I0000000000000000000000000000000000000202"
    yield (
        api.buildbucket_util.test(
            "cherry_pick_patches_with_dependencies",
            tryjob=True,
            git_repo="https://other.googlesource.com/other-project",
        )
        + api.properties(
            **{
                "$fuchsia/checkout": {
                    "cherry_pick_patches": True,
                }
            },
        )
        + api.step_data(
            "checkout.get change details",
            api.json.output(
                {
                    "_number": 300,
                    "branch": "main",
                    "change_id": "Idc82d1483b4be8480aaa87bb48af8d03cfa45858",
                    "project": "other-project",
                    "current_revision": "d4e5f6",
                    "revisions": {
                        "d4e5f6": {
                            "_number": 7,
                            "ref": "refs/changes/00/300/7",
                            "commit": {
                                "message": (
                                    f"Test message\n\nDepends-on: fuchsia:{first_fuchsia_dep_id}\n"
                                    "Change-Id: Idc82d1483b4be8480aaa87bb48af8d03cfa45858\n"
                                )
                            },
                        },
                    },
                }
            ),
        )
        + api.step_data(
            f"checkout.get dependency status for fuchsia:{first_fuchsia_dep_id}",
            api.json.output(
                [
                    {
                        "_number": 201,
                        "branch": "main",
                        "change_id": first_fuchsia_dep_id,
                        "project": "fuchsia",
                        "current_revision": "a1b2c3",
                        "revisions": {
                            "a1b2c3": {
                                "_number": 3,
                                "ref": "refs/changes/01/201/3",
                                "commit": {
                                    "message": (
                                        f"Dep 1\n\nDepends-on: {second_fuchsia_dep_id}\n"
                                        f"Change-Id: {first_fuchsia_dep_id}"
                                    )
                                },
                                "uploader": {"email": "nobody@google.com"},
                            },
                        },
                    }
                ]
            ),
        )
        + api.step_data(
            f"checkout.get dependency status for fuchsia:{second_fuchsia_dep_id}",
            api.json.output(
                [
                    {
                        "_number": 202,
                        "branch": "main",
                        "change_id": second_fuchsia_dep_id,
                        "project": "fuchsia",
                        "current_revision": "e4f5a6",
                        "revisions": {
                            "e4f5a6": {
                                "_number": 5,
                                "ref": "refs/changes/02/202/5",
                                "commit": {
                                    "message": f"Dep 2\n\nChange-Id: {second_fuchsia_dep_id}"
                                },
                                "uploader": {"email": "nobody@google.com"},
                            },
                        },
                    }
                ]
            ),
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch",
            [
                "https://fuchsia.googlesource.com/fuchsia",
                "refs/changes/02/202/5",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch (2)",
            [
                "https://fuchsia.googlesource.com/fuchsia",
                "refs/changes/01/201/3",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch (3)",
            [
                "https://other.googlesource.com/other-project",
                "refs/changes/00/300/7",
            ],
        )
        # Workaround branch is created once for `fuchsia` (across two cherry-picks)
        # and once for `other-project`.
        + api.post_process(post_process.MustRun, "checkout.git checkout (2)")
        + api.post_process(post_process.DoesNotRun, "checkout.git checkout (3)")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "resolve_base_manifest_revision_tryjob",
            tryjob=True,
        )
        + api.properties(InputProperties(resolve_base_manifest_revision=True))
        + api.post_process(post_process.MustRun, "resolve head of 'main' branch")
        + api.post_process(
            post_process.DoesNotRun, "checkout.resolve head of 'main' branch"
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "resolve_base_manifest_revision_from_property",
            revision="gitiles_manifest_rev",
            repo="integration",
        )
        + api.properties(
            InputProperties(
                base_manifest_revision="pinned_rev",
                resolve_base_manifest_revision=True,
            )
        )
        + api.post_process(post_process.DoesNotRun, "resolve head of 'main' branch")
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.jiri import",
            ["-revision", "pinned_rev"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "resolve_base_manifest_revision_empty_property",
            tryjob=True,
            properties=jsonpb.ParseDict(
                {"base_manifest_revision": ""},
                struct_pb2.Struct(),
            ),
        )
        + api.properties(InputProperties(resolve_base_manifest_revision=True))
        + api.post_process(post_process.MustRun, "resolve head of 'main' branch")
        + api.post_process(
            post_process.DoesNotRun, "checkout.resolve head of 'main' branch"
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "resolve_base_manifest_revision_gitiles_commit",
            revision="gitiles_manifest_rev",
            repo="integration",
        )
        + api.properties(InputProperties(resolve_base_manifest_revision=True))
        + api.post_process(post_process.DoesNotRun, "resolve head of 'main' branch")
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.jiri import",
            ["-revision", "gitiles_manifest_rev"],
        )
        + api.post_process(post_process.DropExpectation)
    )
