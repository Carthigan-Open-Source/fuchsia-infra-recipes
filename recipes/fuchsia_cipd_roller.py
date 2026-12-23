# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for rolling CIPD prebuilts into Fuchsia."""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, cast

from google.protobuf import struct_pb2

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.infra.test_multiplier import TestMultiplier
from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.fuchsia_cipd_roller import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    cipd_ensure as cipd_ensure_module,
    cipd_resolver as cipd_resolver_module,
    cipd_util as cipd_util_module,
    debug_symbols as debug_symbols_module,
    jiri as jiri_module,
    raw_result as raw_result_module,
    roll_commit_message as roll_commit_message_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    json as json_module,
    properties as properties_module,
    step as step_module,
    time as time_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    checkout: checkout_module.API
    cipd: cipd_module.API
    cipd_ensure: cipd_ensure_module.API
    cipd_resolver: cipd_resolver_module.API
    cipd_util: cipd_util_module.API
    context: context_module.API
    debug_symbols: debug_symbols_module.API
    jiri: jiri_module.API
    json: json_module.API
    raw_result: raw_result_module.API
    roll_commit_message: roll_commit_message_module.API
    step: step_module.API
    time: time_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    cipd: cipd_module.TEST_API
    jiri: jiri_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API
    time: time_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    props.debug_symbol_attribute = props.debug_symbol_attribute or "debug-symbols"
    props.tag = props.tag or "version"
    props.ref = props.ref or "latest"

    if props.roll_options.roller_owners:
        api.step.empty("owners", step_text=", ".join(props.roll_options.roller_owners))

    checkout = api.checkout.with_options(
        manifest=props.checkout_manifest,
        remote=props.remote,
        project=props.project,
        # Ignore the build input; we should always check out the manifest
        # repository at HEAD before updating the manifest to reduce the
        # likelihood of merge conflicts.
        build_input=build_pb2.Build.Input(),
        default_ref=props.remote_ref.removeprefix("refs/heads/")
        if props.remote_ref
        else "main",
        # This recipe only operates on CIPD package entries in manifests, it
        # doesn't operate on the contents of the packages themselves (except for
        # debug symbol uploads, but that codepath handles the downloading of
        # those packages). So no need to download packages in the checkout.
        fetch_packages=False,
        partial=props.partial_checkout,
        # TODO(olivernewman): A long timeout is necessary because rollers into
        # fuchsia.git do an entire fuchsia checkout, and run on small machines.
        # Update the roller to use a smaller checkout.
        timeout=datetime.timedelta(minutes=45),
    )

    project_path = checkout.project_path(props.manifest_project or props.project)

    packages_requiring_ref = set(props.packages_requiring_ref)

    with api.step.nest("resolve package platforms"), api.context(cwd=project_path):
        unresolved_packages_by_manifest: dict[str, list[str]] = {
            manifest: [str(p) for p in packages]
            for manifest, packages in props.packages_by_manifest.items()
        }
        packages_by_manifest = {}

        for manifest, packages in unresolved_packages_by_manifest.items():
            manifest_resolved_packages = []
            for package in packages:
                resolved_packages = get_platform_specific_packages(
                    api, manifest, package
                )
                manifest_resolved_packages.extend(resolved_packages)
                if package in packages_requiring_ref:
                    packages_requiring_ref.remove(package)
                    packages_requiring_ref.update(resolved_packages)

            packages_by_manifest[manifest] = manifest_resolved_packages

    all_packages = sorted(
        p for packages in packages_by_manifest.values() for p in packages
    )
    assert packages_requiring_ref.issubset(all_packages), (
        "`packages_requiring_ref` must be a subset of the specified packages"
    )

    candidate_versions = api.cipd_resolver.resolve_common_tags(
        ref=props.ref,
        tag_name=props.tag,
        packages=all_packages,
        packages_requiring_ref=packages_requiring_ref,
    )
    if not candidate_versions:
        raise api.step.StepFailure("Failed to resolve a tag to roll to.")

    version = candidate_versions[0]

    with api.step.nest("edit manifests") as presentation, api.context(cwd=project_path):
        changed_packages = []
        # We have to use the non-platform-specific packages here because those
        # are the names that are in the manifests.
        for manifest, packages in sorted(unresolved_packages_by_manifest.items()):
            if manifest_up_to_date(api, manifest, packages, candidate_versions):
                if check_packages_not_stale(
                    api, manifest, packages, props.max_stale_days
                ):
                    continue
                raise api.step.StepFailure(
                    f"packages in manifest {manifest} are stale; nothing to roll for over {props.max_stale_days} days"
                )
            api.cipd_util.check_uploader(
                packages_by_manifest[manifest],
                version,
                props.allowed_package_uploaders,
            )
            changes = api.jiri.edit_manifest(
                manifest,
                packages={package: version for package in packages},
                name=f"jiri edit {manifest}",
            )
            changed_packages.extend(changes["packages"])

        if not changed_packages:
            presentation.step_text = "manifest up-to-date; nothing to roll"
            return api.auto_roller.nothing_to_roll()

        old_version = changed_packages[0]["old_version"]

        # Update the lockfiles.
        for lock_entry in props.lockfiles:
            fields = lock_entry.split("=")
            manifest = fields[0]
            lock = fields[1]
            api.jiri.resolve(
                local_manifest=True,
                output=lock,
                manifests=[manifest],
            )

    multiply = ""
    if props.test_multipliers:
        multipliers = [format_multiplier(m) for m in props.test_multipliers]
        multiply = "\n".join([f"Multiply: {m}" for m in multipliers]) + "\n"

    message = api.roll_commit_message.package(
        packages=all_packages,
        version=version,
        old_version=old_version,
        multiply=multiply,
        divider=props.commit_divider,
        dry_run=props.roll_options.dry_run,
        extra_commit_message_content=props.extra_commit_message_content,
    )

    build_id_dirs: list[config_types.Path] = []
    if props.preroll_debug_symbol_gcs_buckets:
        with (
            api.step.nest("preroll fetch and upload debug symbols"),
            api.context(cwd=project_path),
        ):
            debug_symbol_packages = []
            # Determine which packages are debug symbol packages.
            for manifest, packages in unresolved_packages_by_manifest.items():
                for package in packages:
                    package_def = api.jiri.read_manifest_element(
                        manifest=manifest,
                        element_type="package",
                        element_name=package,
                    )
                    attributes = package_def.get("attributes", "").split(",")
                    if props.debug_symbol_attribute in attributes:
                        debug_symbol_packages.append(package)
            # Attempt to populate preroll GCS buckets with debug symbols. This
            # step serves to check debug symbols for validity e.g. .debug_info
            # sections are present, and to assist symbolization of stack traces
            # from the packages under roll.
            build_id_dirs = api.debug_symbols.fetch_and_upload(
                packages=debug_symbol_packages,
                version=version,
                buckets=props.preroll_debug_symbol_gcs_buckets,
            )

    # Land the changes.
    if props.remote_ref and not props.roll_options.upstream_ref:
        props.roll_options.upstream_ref = props.remote_ref
    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=project_path,
        commit_message=message,
    )
    rolled = change and change.success

    # If roll succeeded, upload any debug symbols that were rolled.
    if rolled and props.postroll_debug_symbol_gcs_buckets:
        with api.context(cwd=project_path):
            api.debug_symbols.upload(
                step_name="postroll upload debug symbols",
                build_id_dirs=build_id_dirs,
                buckets=props.postroll_debug_symbol_gcs_buckets,
            )

    return api.auto_roller.raw_result(
        change,
        success_text=(None if props.roll_options.dry_run else f"Rolled to {version}"),
    )


def format_multiplier(multiplier: TestMultiplier) -> str:
    """Formats a test multiplier into the correct syntax.

    Args:
        multiplier: A infra.test_multiplier.TestMultiplier object.

    Returns:
        A string representation of the multiplier.
    """
    result = multiplier.name
    if multiplier.os:
        result += f" ({multiplier.os})"
    if multiplier.total_runs:
        result += f":{multiplier.total_runs}"
    return result


def manifest_up_to_date(
    api: DEPS,
    manifest: str,
    packages: Iterable[str],
    candidate_versions: Sequence[str],
) -> bool:
    """Determines whether every package in the manifest is pinned to one of
    the candidate versions.

    Args:
        manifest (str): The path to the jiri manifest where the packages are
            pinned.
        packages (seq of str): The names of the packages to check.
        candidate_versions (set of str): Each package must be pinned to one
            of these versions for it to be considered up-to-date. If any
            package is pinned to a version that's *not* in this set, the
            function will return False.
    """
    for package in packages:
        element = api.jiri.read_manifest_element(
            manifest,
            name=f"current version of {package}",
            element_type="package",
            element_name=package,
            step_test_data=lambda: cast(
                json_module.TEST_API, api.json.test_api
            ).output_stream({"version": "version:0"}),
        )
        current_version = element["version"]
        api.step.active_result.presentation.step_text = current_version
        if current_version not in candidate_versions:
            return False
    return True


def check_packages_not_stale(
    api: DEPS, manifest: str, packages: Iterable[str], max_stale_days: int
) -> bool:
    if max_stale_days <= 0:
        return True
    for package in packages:
        element = api.jiri.read_manifest_element(
            manifest,
            name=f"current version of {package}",
            element_type="package",
            element_name=package,
            step_test_data=lambda: cast(
                json_module.TEST_API, api.json.test_api
            ).output_stream({"version": "version:0"}),
        )
        pkg_desc = api.cipd.describe(package, element["version"])
        if api.time.time() - pkg_desc.registered_ts > max_stale_days * 24 * 60 * 60:
            return False
    return True


def get_platform_specific_packages(api: DEPS, manifest: str, package: str) -> list[str]:
    """Resolve the platform-specific versions of a package name.

    Uses jiri to determine the platform-specific versions that are included
    in the manifest.

    For example:
        - If the package doesn't have platform-specific versions:

            "pkgA" -> ["pkgA"]

        - If the manifest specifies that the package is supported on
          mac-amd64 and linux-amd64:

            "pkgA/${platform}" -> ["pkgA/mac-amd64", "pkgA/linux-amd64"]
    """
    # If the package name does contain any CIPD platform variables then no
    # variable expansion is necessary.
    if "${" not in package:
        return [package]
    package_def = api.jiri.read_manifest_element(manifest, "package", package)
    platforms = [
        p.strip() for p in package_def.get("platforms", "").split(",") if p.strip()
    ]

    # Jiri has default platforms that it uses for any platform-dependent
    # package whose manifest element doesn't specify a `packages` field. So
    # Jiri should always return a non-empty list of platforms as long as the
    # package name contains a platform variable. This is just a safety check to
    # ensure we exit early with a clear error message if that assumption is
    # violated.
    assert platforms, (
        "package %s is platform-dependent but its jiri manifest doesn't specify any "
        "platforms"
    ) % package

    return api.cipd_ensure.expand_packages_by_platforms(
        packages=[package],
        platforms=platforms,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    default_packages = ["pkgA", "pkgB", "pkgC"]

    def to_list_value(val: Sequence[str]) -> struct_pb2.ListValue:
        lv = struct_pb2.ListValue()
        lv.extend(val)
        return lv

    def properties(dry_run: bool = False, **kwargs: Any) -> recipe_test_api.TestData:
        remote = "https://fuchsia.googlesource.com/integration"
        props: dict[str, Any] = {
            "project": "integration",
            "checkout_manifest": "minimal",
            "remote": remote,
            "packages_by_manifest": {"chromium/chromium": default_packages},
            "lockfiles": ["integration/flower=integration/jiri.lock"],
            "commit_divider": "BEGIN_FOOTER",
            "roll_options": api.auto_roller.Options(
                remote=remote,
                dry_run=dry_run,
                roller_owners=["nobody@google.com", "noreply@google.com"],
            ),
            "extra_commit_message_content": "playbook link",
            "allowed_package_uploaders": [],
            "partial_checkout": True,
        }
        props.update(kwargs)
        props["packages_by_manifest"] = {
            k: to_list_value(v) for k, v in props["packages_by_manifest"].items()
        }
        return api.properties(InputProperties(**props))

    def check_current_version(pkg: str, version: str) -> recipe_test_api.TestData:
        return api.jiri.read_manifest_element(
            element_name=pkg,
            test_output={"version": version},
            step_name=f"edit manifests.current version of {pkg}",
        )

    def get_platforms(pkg: str, platforms: Sequence[str]) -> recipe_test_api.TestData:
        return api.jiri.read_manifest_element(
            element_name=pkg,
            test_output={"name": pkg, "platforms": ",".join(platforms)},
            step_name=f"resolve package platforms.read manifest for {pkg}",
        )

    # Use this to assert that no commit is made, and thus that no roll CL is
    # created.
    def assert_no_roll() -> recipe_test_api.TestData:
        return api.post_process(post_process.DoesNotRunRE, r".*commit.*")

    def resolved_tags(tags: Sequence[str]) -> recipe_test_api.TestData:
        return api.step_data("resolve common tags", api.json.output(tags))

    yield (
        api.buildbucket_util.test("default_with_multipliers", builder="chromium-roller")
        + properties(
            packages_requiring_ref=default_packages[:1],
            test_multipliers=[{"name": "test1", "total_runs": 5, "os": "linux"}],
        )
        + resolved_tags(["version:2", "version:3"])
        + api.auto_roller.success()
    )

    yield (
        api.buildbucket_util.test("tag_resolution_failed", status="FAILURE")
        + properties()
        + resolved_tags([])
        + assert_no_roll()
    )

    yield (
        api.buildbucket_util.test("one_manifest_up_to_date", builder="chromium-roller")
        + properties(
            packages_by_manifest={
                "chromium/chromium": default_packages[:1],
                "chromium/chromium-other": default_packages[1:],
            },
            test_multipliers=[{"name": "test1", "total_runs": 5}],
        )
        + resolved_tags(["version:2"])
        # pkgA is already up-to-date and is the only package in its manifest,
        # so that manifest need not be updated.
        + check_current_version("pkgA", "version:2")
        + api.auto_roller.success()
    )

    yield (
        api.buildbucket_util.test(
            "stale_packages", builder="chromium-roller", status="FAILURE"
        )
        + properties(
            packages_by_manifest={
                "chromium/chromium": default_packages[:1],
                "chromium/chromium-other": default_packages[1:2],
            },
            max_stale_days=1,
        )
        + resolved_tags(["version:2"])
        # pkgA and pkgB are already up-to-date so the manifests don't need to
        # be updated.
        + check_current_version("pkgA", "version:2")
        + check_current_version("pkgB", "version:2")
        + api.time.seed(1337000000)
        # pkgA is not stale, so we move on to check pkgB.
        + api.step_data(
            "edit manifests.cipd describe pkgA",
            api.cipd.example_describe(
                package_name="pkgA", version="version:2", tstamp=1337000000
            ),
        )
        # pkgB is stale so we return a failure.
        + api.step_data(
            "edit manifests.cipd describe pkgB",
            api.cipd.example_describe(
                package_name="pkgB",
                version="version:2",
                tstamp=1337000000 - 24 * 60 * 60,
            ),
        )
        + assert_no_roll()
    )

    yield (
        api.buildbucket_util.test("noop")
        + properties()
        + resolved_tags(["version:1"])
        + api.step_data(
            "edit manifests.jiri edit chromium/chromium",
            api.json.output({"packages": []}),
        )
    )

    yield (
        api.buildbucket_util.test("default_with_platform", builder="tools-roller")
        + properties(
            packages_by_manifest={
                "fuchsia/prebuilts": ["pkgM/${platform}", "pkgN/${os}-x64"]
            },
            tag="git_revision",
            remote_ref="refs/heads/not-main",
        )
        + get_platforms("pkgM/${platform}", ["mac-amd64", "linux-amd64"])
        + get_platforms("pkgN/${os}-x64", ["linux-amd64"])
        + resolved_tags(["git_revision:a", "git_revision:b"])
        + api.auto_roller.success()
    )

    def fetch_debug_symbols(
        pkg: str, attributes: str | None = None
    ) -> recipe_test_api.TestData:
        test_output = {"path": pkg}
        if attributes:
            test_output["attributes"] = attributes
        return api.jiri.read_manifest_element(
            pkg,
            test_output=test_output,
            nesting="preroll fetch and upload debug symbols",
        )

    yield (
        api.buildbucket_util.test("with_debug_symbols", builder="chromium-roller")
        + properties(
            packages_by_manifest={
                "chromium/chromium": default_packages
                + ["pkgX/debug/${platform}", "pkgY/debug"]
            },
            preroll_debug_symbol_gcs_buckets=["foo-bucket", "bar-bucket"],
            postroll_debug_symbol_gcs_buckets=["baz-bucket"],
        )
        + get_platforms("pkgX/debug/${platform}", ["linux-amd64"])
        + resolved_tags(["version:2"])
        + fetch_debug_symbols(
            "pkgX/debug/${platform}", attributes="debug-symbols,debug-symbols-amd64"
        )
        + fetch_debug_symbols(
            "pkgY/debug", attributes="debug-symbols,debug-symbols-amd64"
        )
        + fetch_debug_symbols("pkgA")
        + fetch_debug_symbols("pkgB")
        + fetch_debug_symbols("pkgC")
        + api.auto_roller.success()
    )

    yield (
        api.buildbucket_util.test("dry_run", builder="chromium-dryrun-roller")
        + properties(dry_run=True)
        + resolved_tags(["version:2"])
        + api.auto_roller.dry_run_success()
    )
