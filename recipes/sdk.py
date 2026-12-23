# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""sdk.py - Builds, tests, and uploads SDKs and companion images.

# Execution overview

## Trigger companion image subbuilds

Optionally trigger companion images for go/fuchsia-sdk-companion-images.

## Trigger core or Bazel SDK subbuild & collect

Trigger a subbuild to build the core or Bazel SDK, which will upload to CAS upon
a successful completion. Collect from CAS.

## Collect companion image subbuilds & upload

Collect any companion images, upload PBv2 metadata, and optionally upload the
companion images to GCS.

## Upload core or Bazel SDK

Upload the core or Bazel SDK to GCS, CAS, and/or CIPD with the appropriate
metadata. This signals availability for downstream use, including any uploaded
companion images from the previous step.

## Orchestrate external presubmit and/or FXT tests

Optionally orchestrate tests against external presubmit(s) to test that the new
SDK (and possibly companion images) are compatible.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from google.protobuf import json_format, struct_pb2

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.recipe_modules.fuchsia.presubmit_util.options import Options as PresubmitOptions
from PB.recipes.fuchsia.fuchsia.build import InputProperties as SubbuildProperties
from PB.recipes.fuchsia.sdk import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    bundle_fetcher as bundle_fetcher_module,
    cas_util as cas_util_module,
    checkout as checkout_module,
    cipd_util as cipd_util_module,
    fxt as fxt_module,
    gsutil as gsutil_module,
    presubmit_util as presubmit_util_module,
    raw_result as raw_result_module,
    subbuild as subbuild_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    archive as archive_module,
    buildbucket as buildbucket_module,
    file as file_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    archive: archive_module.API
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    bundle_fetcher: bundle_fetcher_module.API
    cas_util: cas_util_module.API
    checkout: checkout_module.API
    cipd_util: cipd_util_module.API
    file: file_module.API
    fxt: fxt_module.API
    gsutil: gsutil_module.API
    path: path_module.API
    platform: platform_module.API
    presubmit_util: presubmit_util_module.API
    raw_io: raw_io_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    subbuild: subbuild_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    fxt: fxt_module.TEST_API
    presubmit_util: presubmit_util_module.TEST_API
    properties: properties_module.TEST_API
    subbuild: subbuild_module.TEST_API


# The name of the output file from bundle_fetcher describing the product bundles
# which should be uploaded with the SDK.
PRODUCT_BUNDLES_JSON = "product_bundles.json"

# These represent the locations of the CAS digest for the SDK archives and Bazel
# SDK archives in the output of fuchsia/build.py. Needs to be kept in sync with
# fuchsia/build.py.
SDK_ARCHIVE_OUTPUT_KEY = "sdk_archive_cas_digest"
BAZEL_SDK_OUTPUT_KEY = "bazel_sdk_cas_digest"
RULES_FUCHSIA_OUTPUT_KEY = "rules_fuchsia_cas_digest"
# This represents a map of tool name to CAS digest for the tools listed in the
# tool_overrides property and passed to the fuchsia/build.py recipe through the
# cas_tools property. Needs to be kept in sync with fuchsia/build.py.
CAS_TOOLS_OUTPUT_KEY = "tools_cas_digests"

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    companion_image_builds = {}
    if props.companion_images:
        with api.step.nest("launch companion image subbuilds") as presentation:
            extra_properties = json_format.MessageToDict(
                SubbuildProperties(
                    # It's important *not* to set upload_namespace here so it
                    # defaults to each subbuild's ID to avoid collisions.
                    parent_id=str(api.buildbucket.build.id),
                ),
                preserving_proto_field_name=True,
            )
            companion_image_builds = api.subbuild.launch(
                builder_names=[i.builder for i in props.companion_images],
                presentation=presentation,
                # TODO(olivernewman): Swarming currently breaks if many builds
                # are launched simultaneously with the same
                # swarming_parent_run_id. Set the swarming_parent_run_id param
                # here after that bug is fixed.
                set_swarming_parent_run_id=False,
                can_outlive_parent=False,
                extra_properties=extra_properties,
            )

    with api.step.nest("SDK build") as presentation:
        builder_name = f"{api.buildbucket.build.builder.builder}-subbuild"
        extra_properties = json_format.MessageToDict(
            SubbuildProperties(
                parent_id=str(api.buildbucket.build.id),
                cas_tools=[
                    tool.tool_name for tool in props.sdk_override_configs.tool_overrides
                ],
            ),
            preserving_proto_field_name=True,
        )
        builds = api.subbuild.launch(
            builder_names=[builder_name],
            presentation=presentation,
            extra_properties=extra_properties,
        )
        build_id = builds[builder_name].build_id
        builds = api.subbuild.collect([build_id])
        sdk_build = builds[build_id].build_proto
        assert sdk_build is not None

        sdk_id = sdk_build.output.properties["sdk_id"]
        assert isinstance(sdk_id, str)

        props_dict = json_format.MessageToDict(sdk_build.output.properties)
        update_ref = props_dict.get("cipd_ref")

        api.buildbucket_util.display_builds(
            step_name="check SDK build status",
            builds=[sdk_build],
            raise_on_failure=True,
        )
        # Copy various output properties from the child build to the parent so
        # that tools don't need to look up the child build in order to get these
        # values.
        for prop in (
            api.checkout.CHECKOUT_INFO_PROPERTY,
            api.checkout.CACHED_REVISION_PROPERTY,
            api.checkout.RELEASE_BRANCH_PROPERTY,
            api.checkout.RELEASE_VERSION_PROPERTY,
        ):
            if prop in sdk_build.output.properties:
                presentation.properties[prop] = sdk_build.output.properties[prop]

    core_sdk_archive_path = run_core_sdk_steps(api, sdk_build)

    sdk_id_gcs_prefix = f"development/{sdk_id}"
    sdk_gcs_prefix = f"{sdk_id_gcs_prefix}/sdk"
    sdk_gcs_path = f"{sdk_gcs_prefix}/{api.platform.name}-amd64/{props.sdk_name}.tar.gz"
    cipd_metadata = [
        ("jiri_snapshot", sdk_id),
        ("version", sdk_id),
    ]
    revision = api.buildbucket.build.input.gitiles_commit.id

    bazel_sdk_path = run_bazel_sdk_steps(api, sdk_build)
    rules_fuchsia_path = run_rules_fuchsia_steps(api, sdk_build)

    assert core_sdk_archive_path or bazel_sdk_path, (
        "neither a core nor Bazel SDK were built"
    )

    if bazel_sdk_path:
        assert rules_fuchsia_path, (
            "rules_fuchsia not present when building the Bazel SDK"
        )

    tools_digests = None
    if props.sdk_override_configs.tool_overrides:
        tools_digests = api.subbuild.get_property(sdk_build, CAS_TOOLS_OUTPUT_KEY)

    pbv2_path = None
    package_overrides = {}

    if props.companion_images:
        with api.step.nest("collect companion image subbuilds"):
            companion_image_builds = api.subbuild.collect(
                build_ids=[b.build_id for b in companion_image_builds.values()],
            )
            companion_build_protos = []
            for b in companion_image_builds.values():
                assert b.build_proto is not None
                companion_build_protos.append(b.build_proto)
            api.buildbucket_util.display_builds(
                step_name="check companion image subbuilds",
                builds=companion_build_protos,
                raise_on_failure=True,
            )
        pbv2_path = run_companion_image_steps(
            api,
            companion_build_protos,
            package_overrides,
            props.product_bundles,
        )

    run_upload_steps(
        api,
        props,
        core_sdk_archive_path,
        bazel_sdk_path,
        rules_fuchsia_path,
        tools_digests,
        pbv2_path,
        sdk_id,
        revision,
        sdk_gcs_path,
        sdk_id_gcs_prefix,
        cipd_metadata,
        update_ref,
        package_overrides,
    )

    if package_overrides:
        with api.step.nest("set cas_digests output property") as presentation:
            presentation.properties["cas_digests"] = package_overrides

    if props.HasField("external_testing"):
        with api.step.nest("run external tests"):
            run_external_tests(
                api,
                sdk_id=sdk_id,
                bucket=props.gcs_bucket,
                sdk_gcs_prefix=sdk_gcs_prefix,
                sdk_gcs_path=sdk_gcs_path,
                package_overrides=package_overrides,
                sdk_override_configs=props.sdk_override_configs,
                external_testing=props.external_testing,
                extra_downstream_tests=props.extra_downstream_tests,
            )

    run_fxt_tests = any(
        [
            props.fxt_options.tap_projects,
            props.fxt_options.guitar_config,
            props.fxt_options.piper_presubmit,
        ]
    )

    if run_fxt_tests:
        api.fxt.orchestrate_fxt_tests(
            bucket=props.gcs_bucket,
            namespace=sdk_id,
            package_overrides=package_overrides,
            options=props.fxt_options,
        )


def fetch_sdk_from_subbuild(
    api: DEPS,
    build_proto: build_pb2.Build,
    output_key: str,
    artifact_type: str,
) -> config_types.Path | None:
    with api.step.nest(f"fetch {artifact_type} artifacts"):
        try:
            digest = api.subbuild.get_property(build_proto, output_key)
        except api.step.InfraFailure:
            return None
        output_path = api.path.cleanup_dir / output_key
        api.cas_util.download(digest=digest, output_dir=output_path)
        return output_path


def run_core_sdk_steps(
    api: DEPS, sdk_build: build_pb2.Build
) -> config_types.Path | None:
    core_sdk_path = fetch_sdk_from_subbuild(
        api,
        sdk_build,
        SDK_ARCHIVE_OUTPUT_KEY,
        "sdk",
    )
    if not core_sdk_path:
        return None

    core_sdk_archive_paths = api.file.glob_paths(
        "get core SDK path",
        core_sdk_path,
        "*.tar.gz",
        test_data=["sdk.tar.gz"],
    )
    assert len(core_sdk_archive_paths) == 1
    return core_sdk_archive_paths[0]


def run_bazel_sdk_steps(
    api: DEPS, sdk_build: build_pb2.Build
) -> config_types.Path | None:
    return fetch_sdk_from_subbuild(
        api,
        sdk_build,
        BAZEL_SDK_OUTPUT_KEY,
        "bazel SDK",
    )


def run_rules_fuchsia_steps(
    api: DEPS, sdk_build: build_pb2.Build
) -> config_types.Path | None:
    return fetch_sdk_from_subbuild(
        api,
        sdk_build,
        RULES_FUCHSIA_OUTPUT_KEY,
        "rules_fuchsia",
    )


def run_companion_image_steps(
    api: DEPS,
    companion_build_protos: Sequence[build_pb2.Build],
    package_overrides: dict[str, str],
    product_bundles: Sequence[str],
) -> config_types.Path:
    for build_proto in companion_build_protos:
        try:
            cas_digests = api.subbuild.get_property(
                build_proto,
                "cas_digests",
            )
        except api.step.InfraFailure:
            continue
        for package, digest in cas_digests.items():
            assert package not in package_overrides, (
                f"duplicate overridden package {package}"
            )
            package_overrides[package] = digest

    artifact_gcs_buckets = {
        api.subbuild.get_property(build_proto, "artifact_gcs_bucket")
        for build_proto in companion_build_protos
    }
    assert len(artifact_gcs_buckets) == 1, artifact_gcs_buckets
    artifact_gcs_bucket = artifact_gcs_buckets.pop()

    with api.step.nest("resolve PB metadata"):
        pbv2_dir = api.path.mkdtemp("pbv2")
        api.bundle_fetcher.product_list(
            build_ids=[b.id for b in companion_build_protos],
            gcs_bucket=artifact_gcs_bucket,
            out_dir=pbv2_dir,
            product_bundles=product_bundles,
        )
        pbv2_path = pbv2_dir / PRODUCT_BUNDLES_JSON

    return pbv2_path


def run_upload_steps(
    api: DEPS,
    props: InputProperties,
    core_sdk_archive_path: config_types.Path | None,
    bazel_sdk_path: config_types.Path | None,
    rules_fuchsia_path: config_types.Path | None,
    tools_digests: Mapping[str, str] | None,
    pbv2_path: config_types.Path | None,
    sdk_id: str,
    revision: str,
    sdk_gcs_path: str,
    sdk_id_gcs_prefix: str,
    cipd_metadata: Sequence[tuple[str, str]],
    update_ref: str | None,
    package_overrides: dict[str, str],
) -> None:
    cipd_refs = [update_ref] if update_ref else []

    if core_sdk_archive_path:
        with api.step.nest("upload core SDK"):
            api.gsutil.upload(
                bucket=props.gcs_bucket,
                src=core_sdk_archive_path,
                dst=sdk_gcs_path,
                link_name="core SDK archive",
                unauthenticated_url=True,
            )

            if update_ref:
                upper_update_ref = update_ref.upper()
                api.gsutil.upload(
                    bucket=props.gcs_bucket,
                    src=api.raw_io.input(sdk_id),
                    dst=f"development/{upper_update_ref}_{api.platform.name.upper()}",
                    link_name=upper_update_ref,
                    name=f"upload {update_ref} sdk_id",
                )
                if pbv2_path:
                    # Upload sdk id for sdk builder with images because some
                    # consumers only care about these versions. See
                    # https://fxbug.dev/409359177.
                    api.gsutil.upload(
                        bucket=props.gcs_bucket,
                        src=api.raw_io.input(sdk_id),
                        dst=f"development/{upper_update_ref}_{api.platform.name.upper()}_IMAGES",
                        link_name=upper_update_ref,
                        name=f"upload {update_ref} sdk_id with images",
                    )

            # Extract archive to a directory for CIPD processing.
            cipd_staging_dir = api.path.cleanup_dir / props.sdk_name
            api.file.ensure_directory("create SDK dir", cipd_staging_dir)
            api.archive.extract(
                step_name="unpack SDK archive",
                archive_file=core_sdk_archive_path,
                output=cipd_staging_dir,
            )
            cipd_pkg = (
                f"{props.cipd_root}/sdk/{props.sdk_name}/{api.cipd_util.platform_name}"
            )
            if update_ref:
                api.cipd_util.upload_package(
                    cipd_pkg,
                    cipd_staging_dir,
                    search_tag={"git_revision": revision},
                    repository=None,
                    refs=cipd_refs,
                    metadata=cipd_metadata,
                    tags=dict(cipd_metadata),
                    # The default timeout (5 mins) is sometime not sufficient. See
                    # crbug.com/1404130 for more details.
                    verification_timeout="10m",
                )
            else:
                package_overrides[cipd_pkg] = api.cas_util.upload(cipd_staging_dir)
    if bazel_sdk_path:
        assert rules_fuchsia_path is not None
        cipd_kwargs = {
            "search_tag": {"git_revision": revision},
            "repository": None,
            "refs": cipd_refs,
            "metadata": cipd_metadata,
            "tags": dict(cipd_metadata),
        }
        with api.step.nest("upload bazel SDK"):
            core_cipd_pkg = f"{props.cipd_root}/sdk/core/fuchsia-bazel-rules/{api.cipd_util.platform_name}"
            google_cipd_pkg = f"{props.cipd_root}/sdk/google/fuchsia-bazel-rules/{api.cipd_util.platform_name}"
            pdk_cipd_pkg = f"{props.cipd_root}/sdk/pdk/fuchsia-bazel-rules/{api.cipd_util.platform_name}"
            if props.bazel_sdk_name == "final_fuchsia_sdk":
                cipd_pkg = core_cipd_pkg
            elif props.bazel_sdk_name == "google_bazel_sdk":
                cipd_pkg = google_cipd_pkg
            elif props.bazel_sdk_name == "pdk_sdk":
                cipd_pkg = pdk_cipd_pkg
            else:
                raise api.step.StepFailure(
                    f"bazel_sdk_name `{props.bazel_sdk_name}` is not supported. Only `final_fuchsia_sdk`, `google_bazel_sdk` and `pdk_sdk` are supported."
                )  # pragma: no cover
            if update_ref:
                api.cipd_util.upload_package(cipd_pkg, bazel_sdk_path, **cipd_kwargs)
            else:
                package_overrides[cipd_pkg] = api.cas_util.upload(bazel_sdk_path)

        # Only upload rules_fuchsia if we are uploading the bazel sdk
        with api.step.nest("upload rules_fuchsia"):
            cipd_pkg = f"{props.cipd_root}/development/rules_fuchsia"
            if update_ref:
                api.cipd_util.upload_package(
                    cipd_pkg, rules_fuchsia_path, **cipd_kwargs
                )
            else:
                package_overrides[cipd_pkg] = api.cas_util.upload(rules_fuchsia_path)

    if tools_digests:
        for tool in props.sdk_override_configs.tool_overrides:
            package_overrides[
                tool.cipd_pkg_name.replace("${platform}", api.cipd_util.platform_name)
            ] = tools_digests[tool.tool_name]

    if pbv2_path:
        with api.step.nest("upload PBv2 metadata"):
            pbv2_gcs_path = f"{sdk_id_gcs_prefix}/{PRODUCT_BUNDLES_JSON}"
            api.gsutil.upload(
                bucket=props.gcs_bucket,
                src=pbv2_path,
                dst=pbv2_gcs_path,
                name=f"upload {PRODUCT_BUNDLES_JSON} v2",
                unauthenticated_url=True,
            )
            pbv2_staging_dir = api.path.mkdtemp("pbv2_staging")
            api.file.copy("stage manifest", pbv2_path, pbv2_staging_dir)
            pbv2_cipd_pkg = f"{props.cipd_root}/development/product_bundles/v2"
            if update_ref:
                api.cipd_util.upload_package(
                    pbv2_cipd_pkg,
                    pbv2_staging_dir,
                    search_tag={"git_revision": revision},
                    repository=None,
                    refs=cipd_refs,
                    metadata=cipd_metadata,
                    tags=dict(cipd_metadata),
                )
            else:
                package_overrides[pbv2_cipd_pkg] = api.cas_util.upload(pbv2_staging_dir)


def run_external_tests(
    api: DEPS,
    sdk_id: str,
    bucket: str,
    sdk_gcs_prefix: str,
    sdk_gcs_path: str,
    package_overrides: Mapping[str, str],
    sdk_override_configs: InputProperties.SDKOverrideConfigs,
    external_testing: PresubmitOptions,
    extra_downstream_tests: Sequence[str],
) -> None:
    """Dry-run SDK in an external Buildbucket-based presubmit."""
    file_edits = None
    final_package_overrides = None
    gclient_variables = None

    if sdk_override_configs.use_package_overrides:
        final_package_overrides = package_overrides
    elif sdk_override_configs.use_gclient_variables:
        gclient_variables = {
            "download_fuchsia_sdk": True,
            "fuchsia_sdk_path": sdk_gcs_path,
        }
    elif sdk_override_configs.override_config_file:
        file_edits = [
            (
                sdk_override_configs.override_config_file,
                f"gs://{bucket}/{sdk_gcs_prefix}",
            )
        ]

    build_input = api.buildbucket.build.input
    if build_input.gerrit_changes:
        change = build_input.gerrit_changes[0]
        cl_subject = f"[test] Update fuchsia to include https://{change.host}/c/{change.project}/+/{change.change} (SDK {sdk_id})"
    else:
        cl_subject = f"[test] Update fuchsia to go/bbid/{api.buildbucket.build.id} (SDK {sdk_id})"

    api.presubmit_util.orchestrate(
        options=external_testing,
        cl_subject=cl_subject,
        file_edits=file_edits,
        package_overrides=final_package_overrides,
        gclient_variables=gclient_variables,
        extra_downstream_tests=extra_downstream_tests,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        props = {
            "gcs_bucket": "fuchsia",
            "sdk_name": "core",
            "cipd_root": "fuchsia",
        }
        props.update(kwargs)
        return api.properties(InputProperties(**props))

    def sdk_subbuild(
        output_key: str,
        cas_tools: Sequence[str] = (),
        output_props: dict[str, Any] | None = None,
    ) -> recipe_test_api.TestData:
        output_props = output_props or {}

        output_props.setdefault(output_key, "cas-digest")
        # This recipe requires the SDK subbuild to produce this property.
        output_props.setdefault("sdk_id", "123")
        # Needed for code coverage of the property-propagating logic.
        output_props.setdefault("checkout_info", {"manifest": "foo"})

        if tools_digests := {
            tool: f"cas-digest/{i}" for i, tool in enumerate(cas_tools)
        }:
            output_props.setdefault(CAS_TOOLS_OUTPUT_KEY, tools_digests)

        return api.subbuild.child_build_steps(
            builds=[
                api.subbuild.ci_build_message(
                    build_id=123,
                    builder="builder-subbuild",
                    output_props=output_props,
                    status="SUCCESS",
                )
            ],
            launch_step="SDK build",
            collect_step="SDK build",
        )

    image_build = api.subbuild.ci_build_message(
        builder="###SDK_IMAGE_BUILDER###",
        status="SUCCESS",
        build_id=123456789,
    )
    image_build.output.properties["artifact_gcs_bucket"] = "fuchsia-artifacts"
    image_build.output.properties["gcs_bucket"] = "###BUCKET###"
    image_build.output.properties["cas_digests"] = {"fuchsia/tools/foo": "abc123/50"}
    other_image_build = api.subbuild.ci_build_message(
        builder="###OTHER_SDK_IMAGE_BUILDER###",
        status="SUCCESS",
        build_id=9876543210,
    )
    other_image_build.output.properties["artifact_gcs_bucket"] = "fuchsia-artifacts"
    other_image_build.output.properties["gcs_bucket"] = "###BUCKET###"

    ci_image_builds = api.subbuild.child_build_steps(
        builds=[image_build, other_image_build],
        launch_step="launch companion image subbuilds",
        collect_step="collect companion image subbuilds",
    )

    companion_images = [
        {
            "name": "smart_image",
            "builder": "###SDK_IMAGE_BUILDER###",
        },
        {
            "name": "other_image",
            "builder": "###OTHER_SDK_IMAGE_BUILDER###",
        },
    ]
    yield (
        api.buildbucket_util.test("fxt_tests")
        + properties(
            fxt_options=api.fxt.Options(
                sdk_mode=True,
                tap_projects=["foo"],
                guitar_config=json_format.ParseDict(
                    {"projectfoo": "bar"}, struct_pb2.Struct()
                ),
                piper_presubmit=True,
                use_staging_host=False,
                timeout_secs=60 * 60,
            ),
        )
        + sdk_subbuild(SDK_ARCHIVE_OUTPUT_KEY)
        + api.fxt.orchestrate_fxt_tests(piper_presubmit=True)
    )
    yield (
        api.buildbucket_util.test("external_testing")
        + properties(
            sdk_override_configs=InputProperties.SDKOverrideConfigs(
                override_config_file="override_config",
            ),
            external_testing={
                "downstream_projects": [
                    {
                        "name": "foo",
                        "gerrit_host": "foo-review.googlesource.com",
                        "gerrit_project": "foo-repo",
                    },
                    {
                        "name": "bar",
                        "gerrit_host": "bar-review.googlesource.com",
                        "gerrit_project": "bar-repo",
                    },
                ]
            },
        )
        + sdk_subbuild(SDK_ARCHIVE_OUTPUT_KEY)
        + api.presubmit_util.create_cl("foo", nesting="run external tests")
        + api.presubmit_util.wait_for_presubmit("foo", nesting="run external tests")
        + api.presubmit_util.create_cl("bar", nesting="run external tests")
        + api.presubmit_util.wait_for_presubmit("bar", nesting="run external tests")
    )
    yield (
        api.buildbucket_util.test("external_testing_cq_zero")
        + properties(
            sdk_override_configs=InputProperties.SDKOverrideConfigs(
                override_config_file="override_config",
            ),
            external_testing={
                "downstream_projects": [
                    {
                        "name": "foo",
                        "gerrit_host": "foo-review.googlesource.com",
                        "gerrit_project": "foo-repo",
                        "labels_to_set": {"Commit-Queue": 0},
                    },
                ]
            },
        )
        + sdk_subbuild(SDK_ARCHIVE_OUTPUT_KEY)
        + api.presubmit_util.create_cl("foo", nesting="run external tests")
    )
    yield (
        api.buildbucket_util.test("package_overrides")
        + properties(
            sdk_override_configs=InputProperties.SDKOverrideConfigs(
                use_package_overrides=True,
                tool_overrides=[
                    {
                        "tool_name": "tool1",
                        "cipd_pkg_name": "fuchsia/tool1/${platform}",
                    },
                    {
                        "tool_name": "tool2",
                        "cipd_pkg_name": "fuchsia/tool2/${platform}",
                    },
                ],
            ),
            companion_images=companion_images,
            product_bundles=["smart_image", "other_image"],
            external_testing={
                "downstream_projects": [
                    {
                        "name": "bar",
                        "gerrit_host": "foo-review.googlesource.com",
                        "gerrit_project": "repo",
                    },
                ]
            },
            bazel_sdk_name="final_fuchsia_sdk",
        )
        + sdk_subbuild(
            BAZEL_SDK_OUTPUT_KEY,
            cas_tools=["tool1", "tool2"],
            output_props={RULES_FUCHSIA_OUTPUT_KEY: "rules-fuchsia-digest"},
        )
        + ci_image_builds
        + api.presubmit_util.create_cl("bar", nesting="run external tests")
        + api.presubmit_util.wait_for_presubmit("bar", nesting="run external tests")
    )
    yield (
        api.buildbucket_util.test("gclient_variables")
        + properties(
            sdk_override_configs=InputProperties.SDKOverrideConfigs(
                use_gclient_variables=True,
            ),
            external_testing={
                "downstream_projects": [
                    {
                        "name": "a_builder",
                        "tryjobs": ["foo/try/a_builder"],
                    },
                ]
            },
            companion_images=companion_images,
        )
        + sdk_subbuild(SDK_ARCHIVE_OUTPUT_KEY)
        + ci_image_builds
    )
    yield (
        api.buildbucket_util.test(
            "release_with_companion_images",
            git_ref="refs/heads/releases/foo",
        )
        + properties(
            companion_images=companion_images,
        )
        + sdk_subbuild(
            SDK_ARCHIVE_OUTPUT_KEY,
            output_props={"sdk_id": "0.20191018.0.1", "cipd_ref": "latest"},
        )
        + ci_image_builds
    )
    yield (
        api.buildbucket_util.test(
            "bazel_release",
            git_ref="refs/heads/releases/foo",
        )
        + properties(
            bazel_sdk_name="final_fuchsia_sdk",
        )
        + sdk_subbuild(
            BAZEL_SDK_OUTPUT_KEY,
            output_props={
                RULES_FUCHSIA_OUTPUT_KEY: "rules-fuchsia-digest",
                "sdk_id": "0.20191018.0.1",
                "cipd_ref": "latest",
            },
        )
    )
    yield (
        api.buildbucket_util.test(
            "bazel_pdk_sdk_release",
            git_ref="refs/heads/releases/foo",
        )
        + properties(
            bazel_sdk_name="pdk_sdk",
        )
        + sdk_subbuild(
            BAZEL_SDK_OUTPUT_KEY,
            output_props={
                RULES_FUCHSIA_OUTPUT_KEY: "rules-fuchsia-digest",
                "sdk_id": "0.20191018.0.1",
                "cipd_ref": "latest",
            },
        )
    )
    yield (
        api.buildbucket_util.test(
            "google_bazel_sdk_release",
            git_ref="refs/heads/releases/foo",
        )
        + properties(
            bazel_sdk_name="google_bazel_sdk",
        )
        + sdk_subbuild(
            BAZEL_SDK_OUTPUT_KEY,
            output_props={
                RULES_FUCHSIA_OUTPUT_KEY: "rules-fuchsia-digest",
                "sdk_id": "0.20191018.0.1",
                "cipd_ref": "latest",
            },
        )
    )
    yield (
        api.test("external_testing_tryjob")
        + api.buildbucket.try_build(
            project="fuchsia",
            bucket="try",
            builder="builder",
            change_number=123456,
            patch_set=1,
        )
        + properties(
            sdk_override_configs=InputProperties.SDKOverrideConfigs(
                override_config_file="override_config",
            ),
            external_testing={
                "downstream_projects": [
                    {
                        "name": "foo",
                        "gerrit_host": "foo-review.googlesource.com",
                        "gerrit_project": "foo-repo",
                    },
                ]
            },
        )
        + sdk_subbuild(SDK_ARCHIVE_OUTPUT_KEY)
        + api.presubmit_util.create_cl("foo", nesting="run external tests")
        + api.presubmit_util.wait_for_presubmit("foo", nesting="run external tests")
    )
