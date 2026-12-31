# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import json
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

    def check_override_step_order(check: Any, steps: Mapping[str, Any]) -> None:
        step_names = list(steps)
        check(
            step_names.index("checkout.jiri fetch-packages")
            < step_names.index(
                "checkout.apply package overrides."
                "override prebuilt/third_party/clang/linux-x64.download"
            )
            < step_names.index("checkout.jiri run-hooks")
        )

    yield (
        api.buildbucket_util.test("with_package_overrides", tryjob=True)
        + api.step_data(
            "checkout.read package overrides",
            api.file.read_json(
                {"fuchsia/third_party/clang/${platform}": "a" * 64 + "/123"}
            ),
        )
        + api.step_data(
            "checkout.jiri package",
            api.json.output(
                [
                    {
                        "name": "fuchsia/third_party/clang/${platform}",
                        "path": "[START_DIR]/fuchsia/prebuilt/third_party/clang/linux-x64",
                        "version": "git_revision:pinned",
                        "manifest": "[START_DIR]/fuchsia/manifests/toolchain",
                    }
                ]
            ),
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.jiri fetch-packages",
            ["-package-to-skip=fuchsia/third_party/clang/${platform}"],
        )
        + api.post_process(
            post_process.MustRun,
            "checkout.apply package overrides."
            "override prebuilt/third_party/clang/linux-x64.download",
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.jiri run-hooks",
            ["-fetch-packages=false"],
        )
        + api.post_check(check_override_step_order)
        + api.post_process(post_process.DropExpectation)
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
    ) -> recipe_test_api.TestData:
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

    def make_change_details(
        number: int,
        project: str,
        patchset: int,
        *,
        parent: str | None = None,
        message_footers: str = "",
        uploader: str | None = None,
        extra_revisions: Mapping[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        change_id = f"I{number:040d}"
        rev_id = f"rev{number}"
        commit: dict[str, Any] = {
            "message": f"CL {number}\n\n{message_footers}Change-Id: {change_id}\n",
        }
        if parent is not None:
            commit["parents"] = [{"commit": parent}]
        revision: dict[str, Any] = {
            "_number": patchset,
            "ref": f"refs/changes/{number % 100:02d}/{number}/{patchset}",
            "commit": commit,
        }
        if uploader is not None:
            revision["uploader"] = {"email": uploader}
        revisions = {rev_id: revision}
        if extra_revisions:
            revisions.update(extra_revisions)
        return {
            "_number": number,
            "branch": "main",
            "change_id": change_id,
            "project": project,
            "current_revision": rev_id,
            "revisions": revisions,
        }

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
                project="smart-integration",
                use_incremental_cache=True,
                cache_type="snapshot_cold_mount",
            )
        )
        + api.post_check(
            lambda check, steps: check(
                steps["checkout.get cache commit distance"].cwd
                == "[CACHE]/incremental/integration"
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

    triggering_change = 123456
    ancestor_change_base = 1000

    def ancestor_change(index: int) -> int:
        return ancestor_change_base + index

    def ancestor_changes(count: int) -> list[int]:
        return [ancestor_change(i) for i in range(1, count + 1)]

    def stacked_change_test_data(
        num_ancestors: int,
        depends_on_ancestor: int | None = None,
        non_visible_changes: int = 0,
        unnumbered_ancestor: int | None = None,
    ) -> recipe_test_api.TestData:
        """Simulates a triggering change with a stack of unsubmitted parents.

        The triggering change is `triggering_change` (patchset 7), and each
        unsubmitted parent `i` is `ancestor_change(i)` (patchset 1).
        """

        def change_id(i: int) -> str:
            return f"I{i:040x}"

        def change(i: int, number: int, patchset: int) -> dict[str, Any]:
            footer = ""
            if i == 0 and depends_on_ancestor:
                footer = f"Depends-on: {change_id(depends_on_ancestor)}\n"
            details = {
                "_number": number,
                "branch": "main",
                "change_id": change_id(i),
                "project": "integration",
                "current_revision": f"rev{i}",
                "revisions": {
                    f"rev{i}": {
                        "_number": patchset,
                        "ref": f"refs/changes/{number % 100:02d}/{number}/{patchset}",
                        "commit": {
                            "message": f"Change {i}\n\n{footer}Change-Id: {change_id(i)}\n",
                            "parents": [{"commit": f"rev{i + 1}"}],
                        },
                        "uploader": {"email": "nobody@google.com"},
                    },
                },
            }
            if i and i == unnumbered_ancestor:
                del details["_number"]
            return details

        ancestors = [
            change(i, ancestor_change(i), 1) for i in range(1, num_ancestors + 1)
        ]
        test_data = api.step_data(
            "checkout.get change details",
            api.json.output(change(0, triggering_change, 7)),
        )
        # The triggering change's unsubmitted parents are fetched before its
        # `Depends-on` dependencies are resolved.
        if depends_on_ancestor:
            test_data += api.step_data(
                f"checkout.get dependency status for fuchsia:{change_id(depends_on_ancestor)}",
                api.json.output([ancestors[depends_on_ancestor - 1]]),
            )
        return test_data + api.step_data(
            "checkout.fetch unsubmitted parent changes",
            api.json.output(
                {"changes": ancestors, "non_visible_changes": non_visible_changes}
            ),
        )

    def check_resultdb_sources(
        check: Any,
        steps: Mapping[str, Any],
        changes: list[int],
        is_dirty: bool = False,
    ) -> None:
        req = json.loads(steps["checkout.set resultdb sources"].stdin)
        sources = req["invocation"]["sourceSpec"]["sources"]
        check([int(c["change"]) for c in sources["changelists"]] == changes)
        check(sources.get("isDirty", False) == is_dirty)

    def check_resultdb_patchsets(
        check: Any, steps: Mapping[str, Any], changes: list[tuple[int, int]]
    ) -> None:
        req = json.loads(steps["checkout.set resultdb sources"].stdin)
        sources = req["invocation"]["sourceSpec"]["sources"]
        check(
            [(int(c["change"]), int(c["patchset"])) for c in sources["changelists"]]
            == changes
        )

    def check_resultdb_hosts(
        check: Any, steps: Mapping[str, Any], hosts: list[str]
    ) -> None:
        req = json.loads(steps["checkout.set resultdb sources"].stdin)
        sources = req["invocation"]["sourceSpec"]["sources"]
        check([c["host"] for c in sources["changelists"]] == hosts)

    # Unsubmitted parents and `Depends-on` changes are reported in the ResultDB
    # sources alongside the triggering change, each change only once and in
    # ResultDB's canonical order, so LUCI Analysis ignores the results as test
    # stability evidence and changes in the same stack can't exonerate each
    # other.
    yield (
        api.buildbucket_util.test(
            "stacked_changes_in_resultdb_sources", tryjob=True, repo="integration"
        )
        + stacked_change_test_data(num_ancestors=2, depends_on_ancestor=2)
        + api.post_check(
            check_resultdb_sources, [*ancestor_changes(2), triggering_change]
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Each reported change keeps the patchset that was actually applied: an
    # unsubmitted parent is reported at the patchset in the triggering
    # change's history, not at the triggering change's patchset.
    yield (
        api.buildbucket_util.test(
            "stacked_change_patchsets_in_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + stacked_change_test_data(num_ancestors=2)
        + api.post_check(
            check_resultdb_patchsets,
            [
                (ancestor_change(1), 1),
                (ancestor_change(2), 1),
                (triggering_change, 7),
            ],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Cherry-picking applies visible unsubmitted parents in bottom-up order
    # before the triggering change, so they are reported in ResultDB sources.
    yield (
        api.buildbucket_util.test(
            "stacked_changes_cherry_picked", tryjob=True, repo="integration"
        )
        + api.properties(**{"$fuchsia/checkout": {"cherry_pick_patches": True}})
        + stacked_change_test_data(num_ancestors=2)
        + api.post_check(
            check_resultdb_sources, [*ancestor_changes(2), triggering_change]
        )
        + api.post_process(post_process.DropExpectation)
    )

    # A skipped patch (here the triggering integration change, whose project
    # isn't in the checkout) applies nothing, so its parents aren't reported.
    yield (
        api.buildbucket_util.test(
            "stacked_changes_patch_skipped", tryjob=True, repo="integration"
        )
        + stacked_change_test_data(num_ancestors=2)
        + api.step_data("checkout.jiri project", api.json.output([]))
        + api.post_process(post_process.MustRun, "checkout.skipping patch")
        + api.post_check(check_resultdb_sources, [triggering_change])
        + api.post_process(post_process.DropExpectation)
    )

    # Exactly MAX_RESULTDB_CHANGELISTS changes fit, so the sources are clean.
    yield (
        api.buildbucket_util.test(
            "max_stacked_changes_for_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + stacked_change_test_data(num_ancestors=9)
        + api.post_check(
            check_resultdb_sources, [*ancestor_changes(9), triggering_change]
        )
        + api.post_process(post_process.DropExpectation)
    )

    # ResultDB accepts at most 10 changelists, so the sources of a taller stack
    # are truncated and marked dirty, which disables presubmit exoneration.
    yield (
        api.buildbucket_util.test(
            "too_many_stacked_changes_for_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + stacked_change_test_data(num_ancestors=10)
        + api.post_check(
            check_resultdb_sources,
            [*ancestor_changes(9), triggering_change],
            is_dirty=True,
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Parent changes that the build can't see or identify can't be reported,
    # so the sources are marked dirty.
    yield (
        api.buildbucket_util.test(
            "non_visible_stacked_changes_for_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + stacked_change_test_data(num_ancestors=1, non_visible_changes=1)
        + api.post_check(
            check_resultdb_sources,
            [ancestor_change(1), triggering_change],
            is_dirty=True,
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.buildbucket_util.test(
            "unidentified_stacked_change_for_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + stacked_change_test_data(num_ancestors=2, unnumbered_ancestor=2)
        + api.post_check(
            check_resultdb_sources,
            [ancestor_change(1), triggering_change],
            is_dirty=True,
        )
        + api.post_process(post_process.DropExpectation)
    )

    def dep_change(
        number: int | None,
        patchset: int | None,
        change_id: str,
        rev: str,
        project: str,
        parents: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        ref_number = number if number is not None else 100
        ref_patchset = patchset if patchset is not None else 3
        rev_details: dict[str, Any] = {
            "ref": f"refs/changes/{ref_number % 100:02d}/{ref_number}/{ref_patchset}",
            "commit": {
                "message": f"Dep {ref_number}\n\nChange-Id: {change_id}\n",
                "parents": [{"commit": p} for p in parents],
            },
            "uploader": {"email": "nobody@google.com"},
        }
        if patchset is not None:
            rev_details["_number"] = patchset
        details: dict[str, Any] = {
            "branch": "main",
            "change_id": change_id,
            "project": project,
            "current_revision": rev,
            "revisions": {rev: rev_details},
        }
        if number is not None:
            details["_number"] = number
        return details

    def other_host_dep_test_data(prefix: str, *dep_data: Any, **kwargs: Any) -> Any:
        dep_id = "I" + "d" * 40
        return api.step_data(
            "checkout.get change details",
            api.json.output(
                {
                    "_number": triggering_change,
                    "branch": "main",
                    "change_id": "I" + "a" * 40,
                    "project": "integration",
                    "current_revision": "trev",
                    "revisions": {
                        "trev": {
                            "_number": 7,
                            "ref": f"refs/changes/{triggering_change % 100:02d}/{triggering_change}/7",
                            "commit": {
                                "message": (
                                    f"Change\n\nDepends-on: {prefix}:{dep_id}\n"
                                    f"Change-Id: I{'a' * 40}\n"
                                ),
                            },
                        },
                    },
                }
            ),
        ) + api.step_data(
            f"checkout.get dependency status for {prefix}:{dep_id}", *dep_data, **kwargs
        )

    # Depends-on changes on another host are reported with that (normalized)
    # host...
    yield (
        api.buildbucket_util.test(
            "depends_on_other_host_in_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + other_host_dep_test_data("turquoise-internal")
        + api.post_check(
            check_resultdb_hosts,
            [
                "fuchsia-review.googlesource.com",
                "turquoise-internal-review.googlesource.com",
            ],
        )
        + api.post_check(check_resultdb_sources, [triggering_change, 100])
        + api.post_process(post_process.DropExpectation)
    )

    # Patches are identified by host and ref, and changes by host and change
    # number, so a `Depends-on` change on another host that happens to have
    # the triggering change's number (and therefore its ref) is still
    # reported.
    yield (
        api.buildbucket_util.test(
            "depends_on_same_number_other_host_in_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + other_host_dep_test_data(
            "turquoise-internal",
            api.json.output(
                [
                    dep_change(
                        triggering_change, 7, "I" + "d" * 40, "tqrev", "vendor/foo"
                    )
                ]
            ),
        )
        + api.post_check(
            check_resultdb_hosts,
            [
                "fuchsia-review.googlesource.com",
                "turquoise-internal-review.googlesource.com",
            ],
        )
        + api.post_check(check_resultdb_sources, [triggering_change, triggering_change])
        + api.post_process(post_process.DropExpectation)
    )

    # A `Depends-on` change brings its own unsubmitted parents into the
    # checkout when it's rebased, so they're reported too.
    dep_parent_id = "I" + "e" * 40
    yield (
        api.buildbucket_util.test(
            "depends_on_with_unsubmitted_parent_in_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + other_host_dep_test_data(
            "fuchsia",
            api.json.output(
                [dep_change(100, 9, "I" + "d" * 40, "drev", "fuchsia", ("darev",))]
            ),
        )
        + api.step_data(
            "checkout.fetch unsubmitted parent changes (2)",
            api.json.output(
                {
                    "changes": [
                        dep_change(
                            100, 9, "I" + "d" * 40, "drev", "fuchsia", ("darev",)
                        ),
                        dep_change(150, 2, dep_parent_id, "darev", "fuchsia"),
                    ]
                }
            ),
        )
        + api.post_check(check_resultdb_sources, [100, 150, triggering_change])
        + api.post_process(post_process.DropExpectation)
    )

    # When rebasing a CL that lists `Depends-on` for both a parent (150) and
    # its child (100), 150 is recorded both as an explicit patch and in 100's
    # unsubmitted parents, so ResultDB sources must deduplicate it.
    yield (
        api.buildbucket_util.test(
            "depends_on_stacked_parent_and_child_in_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + api.step_data(
            "checkout.get change details",
            api.json.output(
                make_change_details(
                    triggering_change,
                    "integration",
                    7,
                    message_footers=(
                        f"Depends-on: fuchsia:{dep_parent_id}\n"
                        f"Depends-on: fuchsia:I{'d' * 40}\n"
                    ),
                )
            ),
        )
        + api.step_data(
            f"checkout.get dependency status for fuchsia:{dep_parent_id}",
            api.json.output([dep_change(150, 2, dep_parent_id, "darev", "fuchsia")]),
        )
        + api.step_data(
            f"checkout.get dependency status for fuchsia:I{'d' * 40}",
            api.json.output(
                [dep_change(100, 9, "I" + "d" * 40, "drev", "fuchsia", ("darev",))]
            ),
        )
        + api.step_data(
            "checkout.fetch unsubmitted parent changes (3)",
            api.json.output(
                {
                    "changes": [
                        dep_change(
                            100, 9, "I" + "d" * 40, "drev", "fuchsia", ("darev",)
                        ),
                        dep_change(150, 2, dep_parent_id, "darev", "fuchsia"),
                    ]
                }
            ),
        )
        + api.post_check(check_resultdb_sources, [100, 150, triggering_change])
        + api.post_process(post_process.DropExpectation)
    )

    # When a CL lists `Depends-on` for parent 150 (latest PS3) before child 100
    # (based on 150 PS2 atop unsubmitted grandparent 160 PS1, which itself has
    # `Depends-on: 170`), hitting `visited` on 150 must not drop 160 from
    # ResultDB sources, must still resolve 160's `Depends-on: 170` in both
    # rebase and cherry-pick modes, and must still cherry-pick 160 in
    # cherry-pick mode.
    dep_grandparent_dep = make_change_details(
        170, "fuchsia", 4, uploader="nobody@google.com"
    )
    dep_grandparent = make_change_details(
        160,
        "fuchsia",
        1,
        message_footers=f"Depends-on: fuchsia:{dep_grandparent_dep['change_id']}\n",
    )
    stale_stack_step_data = (
        api.step_data(
            "checkout.get change details",
            api.json.output(
                make_change_details(
                    triggering_change,
                    "integration",
                    7,
                    message_footers=(
                        f"Depends-on: fuchsia:{dep_parent_id}\n"
                        f"Depends-on: fuchsia:I{'d' * 40}\n"
                    ),
                )
            ),
        )
        + api.step_data(
            f"checkout.get dependency status for fuchsia:{dep_parent_id}",
            api.json.output(
                [dep_change(150, 3, dep_parent_id, "darev_ps3", "fuchsia")]
            ),
        )
        + api.step_data(
            f"checkout.get dependency status for fuchsia:I{'d' * 40}",
            api.json.output(
                [dep_change(100, 9, "I" + "d" * 40, "drev", "fuchsia", ("darev_ps2",))]
            ),
        )
        + api.step_data(
            "checkout.fetch unsubmitted parent changes (3)",
            api.json.output(
                {
                    "changes": [
                        dep_change(
                            100, 9, "I" + "d" * 40, "drev", "fuchsia", ("darev_ps2",)
                        ),
                        dep_change(
                            150,
                            2,
                            dep_parent_id,
                            "darev_ps2",
                            "fuchsia",
                            ("rev160",),
                        ),
                        dep_grandparent,
                    ]
                }
            ),
        )
        + api.step_data(
            f"checkout.get dependency status for fuchsia:{dep_grandparent_dep['change_id']}",
            api.json.output([dep_grandparent_dep]),
        )
    )
    yield (
        api.buildbucket_util.test(
            "depends_on_stacked_parent_different_patchset_in_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + stale_stack_step_data
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.jiri patch (2)",
            ["refs/changes/70/170/4"],
        )
        + api.post_check(
            check_resultdb_sources, [100, 150, 160, 170, triggering_change]
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.buildbucket_util.test(
            "depends_on_stacked_parent_different_patchset_cherry_picked",
            tryjob=True,
            repo="integration",
        )
        + api.properties(**{"$fuchsia/checkout": {"cherry_pick_patches": True}})
        + stale_stack_step_data
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch",
            ["refs/changes/50/150/3"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch (2)",
            ["refs/changes/70/170/4"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch (3)",
            ["refs/changes/60/160/1"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch (4)",
            ["refs/changes/00/100/9"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch (5)",
            [f"refs/changes/{triggering_change % 100:02d}/{triggering_change}/7"],
        )
        + api.post_process(post_process.DoesNotRun, "checkout.git fetch (6)")
        + api.post_check(
            check_resultdb_sources, [100, 150, 160, 170, triggering_change]
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Changelists are sorted by host, then project, then change number, the
    # same way ResultDB stores them, so a retried update to the finalized
    # sources matches them exactly.
    yield (
        api.buildbucket_util.test(
            "resultdb_sources_sorted_by_project_before_change",
            tryjob=True,
            repo="integration",
        )
        + other_host_dep_test_data(
            "fuchsia",
            api.json.output([dep_change(100, 9, "I" + "d" * 40, "drev", "vendor/foo")]),
        )
        + api.post_check(check_resultdb_sources, [triggering_change, 100])
        + api.post_process(post_process.DropExpectation)
    )

    # ...unless the builder can't see them (e.g. a public builder), in which
    # case they're neither applied nor reported.
    yield (
        api.buildbucket_util.test(
            "depends_on_no_access_not_in_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + other_host_dep_test_data("turquoise-internal", retcode=1)
        + api.post_check(check_resultdb_hosts, ["fuchsia-review.googlesource.com"])
        + api.post_check(check_resultdb_sources, [triggering_change])
        + api.post_process(post_process.DropExpectation)
    )

    # Gerrit hostnames are case-insensitive but ResultDB only accepts
    # lower-case ones, so a mixed-case `Depends-on` host must be lower-cased
    # (otherwise "set resultdb sources" fails and breaks the build).
    yield (
        api.buildbucket_util.test(
            "depends_on_mixed_case_host_in_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + other_host_dep_test_data("Fuchsia")
        + api.post_check(
            check_resultdb_hosts,
            ["fuchsia-review.googlesource.com", "fuchsia-review.googlesource.com"],
        )
        + api.post_check(check_resultdb_sources, [100, triggering_change])
        + api.post_process(post_process.DropExpectation)
    )

    # A host that ResultDB would reject is left out instead of failing the
    # build, and the sources are marked dirty.
    yield (
        api.buildbucket_util.test(
            "depends_on_invalid_host_not_in_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + other_host_dep_test_data("bad.host")
        + api.post_check(check_resultdb_sources, [triggering_change], is_dirty=True)
        + api.post_process(post_process.DropExpectation)
    )

    # An applied `Depends-on` change that Gerrit didn't identify can't be
    # reported, so the sources are marked dirty.
    yield (
        api.buildbucket_util.test(
            "unidentified_depends_on_for_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + other_host_dep_test_data(
            "fuchsia",
            api.json.output([dep_change(None, 3, "I" + "d" * 40, "drev", "fuchsia")]),
        )
        + api.post_check(check_resultdb_sources, [triggering_change], is_dirty=True)
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.buildbucket_util.test(
            "unidentified_depends_on_patchset_for_resultdb_sources",
            tryjob=True,
            repo="integration",
        )
        + other_host_dep_test_data(
            "fuchsia",
            api.json.output([dep_change(100, None, "I" + "d" * 40, "drev", "fuchsia")]),
        )
        + api.post_check(check_resultdb_sources, [triggering_change], is_dirty=True)
        + api.post_process(post_process.DropExpectation)
    )

    # A plain stack of three unsubmitted fuchsia changes (401 <- 402 <- 400)
    # where the bottom parent (401) depends on a change on another host (403).
    # Cherry-picking must apply 403, 401, 402, 400 in bottom-up order and
    # create the workaround branch only once per project.
    cross_host_dep = make_change_details(
        403, "other-project", 2, uploader="nobody@google.com"
    )
    stack_root = make_change_details(
        401,
        "fuchsia",
        3,
        parent="submitted_base",
        message_footers=f"Depends-on: other:{cross_host_dep['change_id']}\n",
    )
    stack_mid = make_change_details(402, "fuchsia", 4, parent="rev401")
    stack_top = make_change_details(400, "fuchsia", 7, parent="rev402")
    yield (
        api.buildbucket_util.test(
            "cherry_pick_patches_with_unsubmitted_parents",
            tryjob=True,
            git_repo="https://fuchsia.googlesource.com/fuchsia",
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
            api.json.output(stack_top),
        )
        + api.step_data(
            "checkout.fetch unsubmitted parent changes",
            api.json.output({"changes": [stack_top, stack_mid, stack_root]}),
        )
        + api.step_data(
            f"checkout.get dependency status for other:{cross_host_dep['change_id']}",
            api.json.output([cross_host_dep]),
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch",
            [
                "https://other.googlesource.com/other-project",
                "refs/changes/03/403/2",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch (2)",
            [
                "https://fuchsia.googlesource.com/fuchsia",
                "refs/changes/01/401/3",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch (3)",
            [
                "https://fuchsia.googlesource.com/fuchsia",
                "refs/changes/02/402/4",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch (4)",
            [
                "https://fuchsia.googlesource.com/fuchsia",
                "refs/changes/00/400/7",
            ],
        )
        + api.post_process(post_process.DoesNotRun, "checkout.git fetch (5)")
        + api.post_process(post_process.MustRun, "checkout.git checkout (2)")
        + api.post_process(post_process.DoesNotRun, "checkout.git checkout (3)")
        + api.post_process(post_process.DropExpectation)
    )

    # Triggering CL (500) depends on both the top CL (503) and an intermediate
    # parent (502) of a three-CL stack (501 <- 502 <- 503) on another host.
    # Visiting 502 while walking 503's stack must still walk 502's ancestor
    # 501 so the later Depends-on lookup for 502 does not duplicate 502 or
    # cherry-pick it before 501, and without issuing extra stack-fetch RPCs.
    dep_root = make_change_details(
        501, "other-project", 1, parent="submitted_other_base"
    )
    dep_mid = make_change_details(
        502, "other-project", 2, parent="rev501", uploader="nobody@google.com"
    )
    dep_top = make_change_details(
        503, "other-project", 3, parent="rev502", uploader="nobody@google.com"
    )
    trigger = make_change_details(
        500,
        "fuchsia",
        7,
        message_footers=(
            f"Depends-on: other:{dep_top['change_id']}\n"
            f"Depends-on: other:{dep_mid['change_id']}\n"
        ),
    )
    yield (
        api.buildbucket_util.test(
            "cherry_pick_patches_depends_on_intermediate_parent",
            tryjob=True,
            git_repo="https://fuchsia.googlesource.com/fuchsia",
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
            api.json.output(trigger),
        )
        + api.step_data(
            f"checkout.get dependency status for other:{dep_top['change_id']}",
            api.json.output([dep_top]),
        )
        + api.step_data(
            f"checkout.get dependency status for other:{dep_mid['change_id']}",
            api.json.output([dep_mid]),
        )
        + api.step_data(
            "checkout.fetch unsubmitted parent changes (2)",
            api.json.output({"changes": [dep_top, dep_mid, dep_root]}),
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch",
            [
                "https://other.googlesource.com/other-project",
                "refs/changes/01/501/1",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch (2)",
            [
                "https://other.googlesource.com/other-project",
                "refs/changes/02/502/2",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch (3)",
            [
                "https://other.googlesource.com/other-project",
                "refs/changes/03/503/3",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch (4)",
            [
                "https://fuchsia.googlesource.com/fuchsia",
                "refs/changes/00/500/7",
            ],
        )
        + api.post_process(post_process.DoesNotRun, "checkout.git fetch (5)")
        + api.post_process(
            post_process.DoesNotRun, "checkout.fetch unsubmitted parent changes (3)"
        )
        + api.post_process(post_process.MustRun, "checkout.git checkout (2)")
        + api.post_process(post_process.DoesNotRun, "checkout.git checkout (3)")
        + api.post_process(post_process.DropExpectation)
    )

    # Triggering CL (600) is based on PS4 of its stacked parent (601), while
    # 601's latest patchset is PS5, and 600 also lists `Depends-on: 601`.
    # Walking stacked parents before Depends-on footers must cherry-pick PS4
    # (the revision 600 is actually based on), avoid applying 601 twice, and
    # skip an extra stack-fetch RPC for 601.
    parent_id = f"I{601:040d}"
    parent_ps4 = {
        "_number": 4,
        "ref": "refs/changes/01/601/4",
        "commit": {
            "message": f"CL 601\n\nChange-Id: {parent_id}\n",
            "parents": [{"commit": "submitted_base"}],
        },
    }
    parent_multi_ps = make_change_details(
        601,
        "fuchsia",
        5,
        parent="submitted_base",
        uploader="nobody@google.com",
        extra_revisions={"rev601_ps4": parent_ps4},
    )
    child_on_older_ps = make_change_details(
        600,
        "fuchsia",
        7,
        parent="rev601_ps4",
        message_footers=f"Depends-on: {parent_id}\n",
    )
    yield (
        api.buildbucket_util.test(
            "cherry_pick_patches_prefers_stacked_parent_patchset",
            tryjob=True,
            git_repo="https://fuchsia.googlesource.com/fuchsia",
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
            api.json.output(child_on_older_ps),
        )
        + api.step_data(
            "checkout.fetch unsubmitted parent changes",
            api.json.output({"changes": [child_on_older_ps, parent_multi_ps]}),
        )
        + api.step_data(
            f"checkout.get dependency status for fuchsia:{parent_id}",
            api.json.output([parent_multi_ps]),
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch",
            [
                "https://fuchsia.googlesource.com/fuchsia",
                "refs/changes/01/601/4",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch (2)",
            [
                "https://fuchsia.googlesource.com/fuchsia",
                "refs/changes/00/600/7",
            ],
        )
        + api.post_process(post_process.DoesNotRun, "checkout.git fetch (3)")
        + api.post_process(
            post_process.DoesNotRun, "checkout.fetch unsubmitted parent changes (2)"
        )
        + api.post_process(post_process.MustRun, "checkout.git checkout")
        + api.post_process(post_process.DoesNotRun, "checkout.git checkout (2)")
        + api.post_process(post_process.DropExpectation)
    )
