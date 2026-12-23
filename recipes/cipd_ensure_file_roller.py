# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Update CIPD ensure files in a Git repository."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from google.protobuf import struct_pb2

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.cipd_ensure_file_roller import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    buildbucket_util as buildbucket_util_module,
    cipd_ensure as cipd_ensure_module,
    cipd_resolver as cipd_resolver_module,
    cipd_util as cipd_util_module,
    git_checkout as git_checkout_module,
    raw_result as raw_result_module,
    roll_commit_message as roll_commit_message_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    cipd: cipd_module.API
    cipd_ensure: cipd_ensure_module.API
    cipd_resolver: cipd_resolver_module.API
    cipd_util: cipd_util_module.API
    git_checkout: git_checkout_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    roll_commit_message: roll_commit_message_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    cipd: cipd_module.TEST_API
    cipd_ensure: cipd_ensure_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    props.tag = props.tag or "version"
    props.ref = props.ref or "latest"

    # Note that we only support Git checkouts. Jiri checkouts are not expected
    # to have CIPD ensure files.
    checkout_dir = api.path.mkdtemp("checkout")
    api.git_checkout(props.remote, path=checkout_dir)

    all_packages = []
    expanded_packages_by_ensure_file: dict[str, list[str]] = {}
    packages_by_ensure_file: dict[str, list[str]] = {
        ensure_file: [str(p) for p in packages]
        for ensure_file, packages in props.packages_by_ensure_file.items()
    }
    for ensure_file, packages in packages_by_ensure_file.items():
        platforms = api.cipd_ensure.get_platforms(
            f"get platforms for {ensure_file}",
            ensure_file=checkout_dir / ensure_file,
        )
        expanded_packages = api.cipd_ensure.expand_packages_by_platforms(
            packages=packages,
            platforms=platforms,
        )
        expanded_packages_by_ensure_file[ensure_file] = expanded_packages
        all_packages += expanded_packages

    all_packages = sorted(all_packages)

    candidate_versions = api.cipd_resolver.resolve_common_tags(
        ref=props.ref,
        tag_name=props.tag,
        packages=all_packages,
    )
    version = candidate_versions[0]

    for ensure_file, packages in packages_by_ensure_file.items():
        api.cipd_util.check_uploader(
            expanded_packages_by_ensure_file[ensure_file],
            version,
            props.allowed_package_uploaders,
        )
        api.cipd_ensure.update_packages(
            f"update {ensure_file}",
            ensure_file=checkout_dir / ensure_file,
            packages=packages,
            version=version,
        )
        api.cipd.ensure_file_resolve(checkout_dir / ensure_file)

    commit_message = api.roll_commit_message.package(
        packages=all_packages,
        version=version,
        dry_run=props.roll_options.dry_run,
    )

    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=checkout_dir,
        commit_message=commit_message,
    )
    return api.auto_roller.raw_result(change)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    ensure_file = "foo.ensure"
    packages = ["fuchsia/foo/${platform}", "fuchsia/bar/${platform}"]
    allowed_uploader = "service@fuchsia-service-accounts.iam.gserviceaccount.com"
    packages_lv = struct_pb2.ListValue()
    packages_lv.extend(packages)
    default_props = api.properties(
        InputProperties(
            packages_by_ensure_file={ensure_file: packages_lv},
            remote="https://fuchsia.googlesource.com/integration",
            roll_options=api.auto_roller.Options(
                remote="https://fuchsia.googlesource.com/integration",
            ),
            allowed_package_uploaders=[allowed_uploader],
        )
    )

    def resolved_tags(tags: Sequence[str]) -> recipe_test_api.TestData:
        return api.step_data("resolve common tags", api.json.output(tags))

    def cipd_describe(
        pkg: str,
        user: str = allowed_uploader,
    ) -> recipe_test_api.TestData:
        return api.override_step_data(
            f"check package uploader.{pkg}.cipd describe {pkg}",
            api.cipd.example_describe(pkg, user=f"user:{user}"),
        )

    platforms = ["linux-amd64", "linux-arm64", "mac-amd64"]
    expanded_packages = [
        "fuchsia/bar/linux-amd64",
        "fuchsia/bar/linux-arm64",
        "fuchsia/bar/mac-amd64",
        "fuchsia/foo/linux-amd64",
        "fuchsia/foo/linux-arm64",
        "fuchsia/foo/mac-amd64",
    ]
    test_data = (
        api.buildbucket_util.test("roll", builder="cipd-roller")
        + resolved_tags(["version:newest", "version:newer"])
        + api.cipd_ensure.get_platforms(
            f"get platforms for {ensure_file}",
            platforms,
        )
        + api.cipd_ensure.update_packages(f"update {ensure_file}", packages)
        + api.auto_roller.success()
        + default_props
    )
    for pkg in expanded_packages:
        test_data += cipd_describe(pkg)
    yield test_data

    unauthorized_test_data = (
        api.buildbucket_util.test(
            "unauthorized_non_host_uploader",
            builder="cipd-roller",
            status="FAILURE",
        )
        + resolved_tags(["version:newest", "version:newer"])
        + api.cipd_ensure.get_platforms(
            f"get platforms for {ensure_file}",
            platforms,
        )
        + default_props
        + api.post_process(
            post_process.MustRun,
            "check package uploader.fuchsia/foo/mac-amd64.not uploaded by allowlisted service account",
        )
        + api.post_process(post_process.DropExpectation)
    )
    for pkg in expanded_packages:
        user = (
            "untrusted@example.com"
            if pkg == "fuchsia/foo/mac-amd64"
            else allowed_uploader
        )
        unauthorized_test_data += cipd_describe(pkg, user=user)
    yield unauthorized_test_data
