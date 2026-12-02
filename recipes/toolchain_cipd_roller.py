# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for rolling Clang and Rust toolchain CIPD prebuilts into Fuchsia."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.toolchain_cipd_roller import InputProperties, ResolveMode

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    cipd_ensure as cipd_ensure_module,
    cipd_resolver as cipd_resolver_module,
    cipd_util as cipd_util_module,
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
    jiri: jiri_module.API
    json: json_module.API
    raw_result: raw_result_module.API
    roll_commit_message: roll_commit_message_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    cipd: cipd_module.TEST_API
    jiri: jiri_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

RUST_CIPD_PREFIX = "fuchsia/third_party/rust"
CLANG_CIPD_PREFIX = "fuchsia/third_party/clang"
RUST_TAG = "git_revisions"
CLANG_TAG = "git_revision"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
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
        # This recipe only operates on CIPD package entries in manifests, it
        # doesn't operate on the contents of the packages themselves (except for
        # debug symbol uploads, but that codepath handles the downloading of
        # those packages). So no need to download packages in the checkout.
        fetch_packages=False,
    )

    project_path = checkout.project_path(props.manifest_project or props.project)

    with api.step.nest("resolve package platforms"), api.context(cwd=project_path):
        unresolved_packages_by_manifest = props.packages_by_manifest
        packages_by_manifest = {}

        for manifest, packages in unresolved_packages_by_manifest.items():
            manifest_resolved_packages = []
            for package in packages:
                resolved_packages = get_platform_specific_packages(
                    api, manifest, package
                )
                manifest_resolved_packages.extend(resolved_packages)

            packages_by_manifest[manifest] = manifest_resolved_packages

    all_packages = sorted(
        p for packages in packages_by_manifest.values() for p in packages
    )

    clang_packages = []
    rust_packages = []
    for p in all_packages:
        if p.startswith(CLANG_CIPD_PREFIX):
            clang_packages.append(p)
        elif p.startswith(RUST_CIPD_PREFIX):
            rust_packages.append(p)

    # Roller will attempt to resolve the corresponding rust package first.
    # The clang revision can be retrieved from the rust git_version tag.
    cipd_ref_map = {
        ResolveMode.TOOLCHAIN_LATEST: "latest",
        ResolveMode.TOOLCHAIN_INTEGRATION_CLANG: "latest-integration-clang",
        ResolveMode.TOOLCHAIN_INTEGRATION_RUST: "latest-integration-rust",
    }
    rust_ref = cipd_ref_map[props.resolve_mode]
    candidate_rust_versions = api.cipd_resolver.resolve_common_tags(
        ref=rust_ref,
        tag_name=RUST_TAG,
        packages=rust_packages,
        packages_requiring_ref=rust_packages,
    )
    if not candidate_rust_versions:
        raise api.step.StepFailure(
            f"Failed to resolve the rust packages from ref {rust_ref}."
        )  # pragma: no cover
    candidate_rust_version = candidate_rust_versions[0]
    rust_git_version_tags = candidate_rust_version.split(",")
    if len(rust_git_version_tags) != 2:
        raise api.step.StepFailure(
            f"Candidate rust package {candidate_rust_version} does not contain llvm revision"
        )  # pragma: no cover
    candidate_llvm_version = f"{CLANG_TAG}:{rust_git_version_tags[1].strip()}"

    with api.context(cwd=project_path):
        mismatch = find_pinned_integration_mismatch(
            api,
            resolve_mode=props.resolve_mode,
            rust_ref=rust_ref,
            packages_by_manifest=unresolved_packages_by_manifest,
            candidate_rust_version=candidate_rust_version,
            candidate_llvm_version=candidate_llvm_version,
        )
    if mismatch:
        return result_pb2.RawResult(
            status=common_pb2.SUCCESS,
            summary_markdown=f"Nothing to roll: {mismatch}",
        )

    for p in clang_packages:
        instances = api.cipd.search(package_name=p, tag=candidate_llvm_version)
        if len(instances) != 1:
            raise api.step.StepFailure(
                f"Candidate clang package {p} cannot be resolved to version {candidate_llvm_version}"
            )  # pragma: no cover

    with api.step.nest("edit manifests") as presentation, api.context(cwd=project_path):
        changed_packages = []
        # We have to use the non-platform-specific packages here because those
        # are the names that are in the manifests.
        for manifest, packages in sorted(unresolved_packages_by_manifest.items()):
            rolled_package = {}
            for p in packages:
                if p.startswith(CLANG_CIPD_PREFIX):
                    pkg_version = candidate_llvm_version
                else:
                    pkg_version = candidate_rust_version
                rolled_package[p] = pkg_version
                api.cipd_util.check_uploader(
                    [p], pkg_version, props.allowed_package_uploaders
                )
            if not manifest_up_to_date(api, manifest, rolled_package):
                changes = api.jiri.edit_manifest(
                    manifest,
                    packages=rolled_package,
                    name=f"jiri edit {manifest}",
                )
                for c in changes["packages"]:
                    resolved_pkgs = get_platform_specific_packages(
                        api, manifest, c["name"]
                    )
                    for resolved_p in resolved_pkgs:
                        changed_packages.append(
                            {
                                "name": resolved_p,
                                "new_version": c["new_version"],
                                "old_version": c["old_version"],
                            }
                        )

        if not changed_packages:
            presentation.step_text = "manifest up-to-date; nothing to roll"
            return api.auto_roller.nothing_to_roll()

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
    with api.step.nest("generate commit message") as pres:
        message = api.roll_commit_message.multi_packages(
            changed_packages=changed_packages,
            multiply="",
            dry_run=props.roll_options.dry_run,
            title_packages="toolchain",
            title_version=candidate_rust_version,
        )
        pres.properties["candidate_llvm_version"] = candidate_llvm_version
        pres.properties["candidate_rust_version"] = candidate_rust_version

    def check_and_update_ref(
        api: DEPS, p: str, version: str, refs: Sequence[str]
    ) -> None:
        instance = api.cipd.describe(p, version)
        already_set_refs = []
        for entry in instance.refs:
            if entry.ref in refs:
                api.step.empty(f"already set ref {entry.ref}")
                already_set_refs.append(entry.ref)
        if len(already_set_refs) == len(refs):
            api.step.empty("All refs were already set.")
            return
        api.cipd.set_ref(package_name=p, version=version, refs=refs)

    # Update the refs if they are present
    if props.cipd_refs_to_set:
        # TODO(fxbug.dev/462540873): Document the different CIPD refs used for toolchain rolls
        with api.step.nest("Set nightly refs"):
            for p in clang_packages:
                check_and_update_ref(
                    api, p, candidate_llvm_version, props.cipd_refs_to_set
                )
            for p in rust_packages:
                check_and_update_ref(
                    api, p, candidate_rust_version, props.cipd_refs_to_set
                )

    # Land the changes.
    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=project_path,
        commit_message=message,
    )
    return api.auto_roller.raw_result(
        change,
        success_text=(
            None
            if props.roll_options.dry_run
            else f"Rolled to {candidate_rust_version}"
        ),
    )


def find_pinned_integration_mismatch(
    api: DEPS,
    resolve_mode: ResolveMode,
    rust_ref: str,
    packages_by_manifest: Mapping[str, Iterable[Any]],
    candidate_rust_version: str,
    candidate_llvm_version: str,
) -> str | None:
    """Returns a mismatch message if an integration roll would change its pinned tool."""
    extract: Callable[[str], str]
    if resolve_mode == ResolveMode.TOOLCHAIN_INTEGRATION_CLANG:
        prefix = CLANG_CIPD_PREFIX
        default_version = candidate_llvm_version
        extract = lambda v: v
    elif resolve_mode == ResolveMode.TOOLCHAIN_INTEGRATION_RUST:
        prefix = RUST_CIPD_PREFIX
        default_version = candidate_rust_version
        extract = lambda v: v.split(",", 1)[0].split(":", 1)[-1].strip()
    else:
        return None

    expected = extract(default_version)
    pinned_packages = [
        (manifest, pkg)
        for manifest, pkgs in sorted(packages_by_manifest.items())
        for pkg in pkgs
        if pkg.startswith(prefix)
    ]

    with api.step.nest("verify pinned integration version") as presentation:
        for manifest, pkg in pinned_packages:
            element = api.jiri.read_manifest_element(
                manifest,
                name=f"current version of {pkg}",
                element_type="package",
                element_name=pkg,
                step_test_data=lambda: api.json.test_api.output_stream(
                    {"version": default_version}
                ),
            )
            current_version = element["version"]
            api.step.active_result.presentation.step_text = current_version
            if extract(current_version) != expected:
                mismatch = (
                    f"Candidate {expected} from ref {rust_ref} does not match "
                    f"pinned {current_version} for {prefix} in {manifest}."
                )
                presentation.status = api.step.WARNING
                presentation.step_text = mismatch
                return mismatch
    return None


def manifest_up_to_date(api: DEPS, manifest: str, packages: Mapping[str, str]) -> bool:
    """Determines whether every package in the manifest is pinned to one of
    the candidate versions.

    Args:
        manifest (str): The path to the jiri manifest where the packages are
            pinned.
        packages (map of str:str): The names of the packages and its candidate
            versions.
    """
    for package, candidate_version in packages.items():
        element = api.jiri.read_manifest_element(
            manifest,
            name=f"current version of {package}",
            element_type="package",
            element_name=package,
            step_test_data=lambda: api.json.test_api.output_stream(
                {"version": "git_revision:" + "e" * 40 + "," + "f" * 40}
            ),
        )
        current_version = element["version"]
        if current_version != candidate_version:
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
    default_packages = [
        "fuchsia/third_party/clang/linux-amd64",
        "fuchsia/third_party/rust/host/linux-amd64",
    ]

    def properties(dry_run: bool = False, **kwargs: Any) -> recipe_test_api.TestData:
        remote = "https://fuchsia.googlesource.com/integration"
        packages_by_manifest = kwargs.pop(
            "packages_by_manifest",
            {"manifest/toolchain": default_packages},
        )
        resolve_mode = kwargs.pop("resolve_mode", 0)
        if isinstance(resolve_mode, str):
            resolve_mode = getattr(ResolveMode, resolve_mode)

        roll_options = kwargs.pop(
            "roll_options",
            api.auto_roller.Options(
                remote=remote,
                dry_run=dry_run,
                roller_owners=["nobody@google.com", "noreply@google.com"],
            ),
        )

        props = {
            "project": "fuchsia",
            "checkout_manifest": "minimal",
            "remote": remote,
            "lockfiles": ["manifest/toolchain=manifest/jiri.lock"],
            "allowed_package_uploaders": [],
            "cipd_refs_to_set": ["nightly"],
        }
        props.update(kwargs)
        proto_msg = InputProperties(
            roll_options=roll_options,
            resolve_mode=resolve_mode,
            **props,
        )
        for manifest, packages in packages_by_manifest.items():
            proto_msg.packages_by_manifest[manifest].extend(packages)
        return api.properties(proto_msg)

    def get_platforms_read(
        pkg: str, platforms: Iterable[str]
    ) -> recipe_test_api.TestData:
        return api.jiri.read_manifest_element(
            element_name=pkg,
            test_output={"name": pkg, "platforms": ",".join(platforms)},
            step_name=f"resolve package platforms.read manifest for {pkg}",
        )

    def get_platforms_edit(
        pkg: str, platforms: Iterable[str]
    ) -> recipe_test_api.TestData:
        return api.jiri.read_manifest_element(
            element_name=pkg,
            test_output={"name": pkg, "platforms": ",".join(platforms)},
            step_name=f"edit manifests.read manifest for {pkg}",
        )

    # Use this to assert that no commit is made, and thus that no roll CL is
    # created.
    def assert_no_roll() -> recipe_test_api.TestData:
        return api.post_process(post_process.DoesNotRunRE, r".*commit.*")

    def resolved_tags(tags: Sequence[str]) -> recipe_test_api.TestData:
        return api.step_data("resolve common tags", api.json.output(tags))

    def pinned_version(pkg: str, version: str) -> recipe_test_api.TestData:
        return api.jiri.read_manifest_element(
            element_name=pkg,
            test_output={"version": version},
            step_name=f"verify pinned integration version.current version of {pkg}",
        )

    def cipd_describe(package: str, version: str, ref: str) -> recipe_test_api.TestData:
        return api.step_data(
            f"Set nightly refs.cipd describe {package}",
            api.cipd.example_describe(
                package,
                version,
                test_data_refs=(ref,),
            ),
        )

    yield (
        api.buildbucket_util.test(
            "default_with_multipliers", builder="toolchain-roller"
        )
        + properties()
        + resolved_tags(
            [
                "git_revision:" + "a" * 40 + "," + "b" * 40,
                "git_revision:" + "c" * 40 + "," + "d" * 40,
            ]
        )
        + api.auto_roller.success()
    )

    yield (
        api.buildbucket_util.test(
            "default_with_refs_already_set", builder="toolchain-roller"
        )
        + properties()
        + resolved_tags(
            [
                "git_revisions:" + "a" * 40 + "," + "b" * 40,
                "git_revisions:" + "c" * 40 + "," + "d" * 40,
            ]
        )
        + cipd_describe(
            package="fuchsia/third_party/rust/host/linux-amd64",
            version="git_revisions:" + "a" * 40 + "," + "b" * 40,
            ref="nightly",
        )
        + cipd_describe(
            package="fuchsia/third_party/clang/linux-amd64",
            version="git_revision:" + "b" * 40,
            ref="nightly",
        )
        + api.auto_roller.success()
    )

    yield (
        api.buildbucket_util.test("tag_resolution_failed", status="FAILURE")
        + properties()
        + resolved_tags([])
        + assert_no_roll()
    )

    yield (
        api.buildbucket_util.test("noop")
        + properties()
        + resolved_tags(["git_revision:" + "e" * 40 + "," + "f" * 40])
        + api.step_data(
            "edit manifests.current version of fuchsia/third_party/clang/linux-amd64",
            stdout=api.json.output({"version": "git_revision:" + "f" * 40}),
        )
    )

    yield (
        api.buildbucket_util.test(
            "toolchain_roll_latest", builder="clang-rust-dryrun-roller"
        )
        + properties(
            packages_by_manifest={
                "manifest/toolchain": [
                    "fuchsia/third_party/clang/${platform}",
                    "fuchsia/third_party/rust/host/${platform}",
                ]
            },
            resolve_mode="TOOLCHAIN_LATEST",
            dry_run=True,
        )
        + api.step_data(
            "resolve common tags",
            api.json.output(
                [
                    "git_revision:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa,bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                ]
            ),
        )
        + get_platforms_read("fuchsia/third_party/clang/${platform}", ["linux-amd64"])
        + get_platforms_read(
            "fuchsia/third_party/rust/host/${platform}", ["linux-amd64"]
        )
        + get_platforms_edit("fuchsia/third_party/clang/${platform}", ["linux-amd64"])
        + get_platforms_edit(
            "fuchsia/third_party/rust/host/${platform}", ["linux-amd64"]
        )
        + api.auto_roller.dry_run_success()
    )

    yield (
        api.buildbucket_util.test("clang_processed_last", builder="toolchain-roller")
        + properties(
            packages_by_manifest={
                "manifest/toolchain": [
                    "fuchsia/third_party/rust/host/linux-amd64",
                    "fuchsia/third_party/clang/linux-amd64",
                ]
            },
        )
        + resolved_tags(
            [
                "git_revision:" + "a" * 40 + "," + "b" * 40,
            ]
        )
        + api.auto_roller.success()
        + api.auto_roller.summary(
            r"^Rolled to git_revision:" + "a" * 40 + "," + "b" * 40 + r"\."
        )
        + api.post_check(post_process.DoesNotRun, "verify pinned integration version")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("integration_clang")
        + properties(resolve_mode="TOOLCHAIN_INTEGRATION_CLANG", dry_run=True)
        + resolved_tags(["git_revisions:" + "a" * 40 + "," + "b" * 40])
        + pinned_version(
            "fuchsia/third_party/clang/linux-amd64", "git_revision:" + "b" * 40
        )
        + api.auto_roller.dry_run_success()
        + api.post_check(
            post_process.StepCommandContains,
            "resolve common tags",
            ["-ref", "latest-integration-clang"],
        )
        + api.post_check(post_process.MustRun, "verify pinned integration version")
        + api.auto_roller.summary(r"^Dry run succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("integration_clang_mismatch")
        + properties(resolve_mode="TOOLCHAIN_INTEGRATION_CLANG", dry_run=True)
        + resolved_tags(["git_revisions:" + "a" * 40 + "," + "b" * 40])
        + pinned_version(
            "fuchsia/third_party/clang/linux-amd64", "git_revision:" + "f" * 40
        )
        + api.auto_roller.summary(
            rf"^Nothing to roll: Candidate git_revision:{'b' * 40} from ref "
            rf"latest-integration-clang does not match pinned git_revision:{'f' * 40} "
            r"for fuchsia/third_party/clang in manifest/toolchain\.$"
        )
        + api.post_check(post_process.StepWarning, "verify pinned integration version")
        + api.post_check(post_process.DoesNotRun, "edit manifests")
        + assert_no_roll()
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("integration_rust")
        + properties(resolve_mode="TOOLCHAIN_INTEGRATION_RUST", dry_run=True)
        + resolved_tags(["git_revisions:" + "a" * 40 + "," + "b" * 40])
        + pinned_version(
            "fuchsia/third_party/rust/host/linux-amd64",
            "git_revisions:" + "a" * 40 + "," + "f" * 40,
        )
        + api.auto_roller.dry_run_success()
        + api.post_check(
            post_process.StepCommandContains,
            "resolve common tags",
            ["-ref", "latest-integration-rust"],
        )
        + api.post_check(post_process.MustRun, "verify pinned integration version")
        + api.auto_roller.summary(r"^Dry run succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("integration_rust_mismatch")
        + properties(resolve_mode="TOOLCHAIN_INTEGRATION_RUST", dry_run=True)
        + resolved_tags(["git_revisions:" + "a" * 40 + "," + "b" * 40])
        + pinned_version(
            "fuchsia/third_party/rust/host/linux-amd64",
            "git_revisions:" + "e" * 40 + "," + "f" * 40,
        )
        + api.auto_roller.summary(
            rf"^Nothing to roll: Candidate {'a' * 40} from ref "
            rf"latest-integration-rust does not match pinned "
            rf"git_revisions:{'e' * 40},{'f' * 40} "
            r"for fuchsia/third_party/rust in manifest/toolchain\.$"
        )
        + api.post_check(post_process.StepWarning, "verify pinned integration version")
        + api.post_check(post_process.DoesNotRun, "edit manifests")
        + assert_no_roll()
        + api.post_process(post_process.DropExpectation)
    )
