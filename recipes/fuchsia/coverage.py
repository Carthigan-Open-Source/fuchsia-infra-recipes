# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for processing code coverage.

# Execution overview

## Get build results

This recipe gets or triggers coverage builders and collects the results.

## Checkout + Build

It creates a checkout and builds the generated files so that these
can be uploaded with the coverage report to GCS.

## Process coverage

It collects the test results from all the coverage builders and generates a
coverage report based on the coverage data.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlparse

from google.protobuf import json_format, struct_pb2

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    builds_service as builds_service_pb2,
    common as common_pb2,
)
from PB.infra.coverage import CoverageCollectionType
from PB.recipe_engine.result import RawResult
from PB.recipe_modules.recipe_engine.led.properties import (
    InputProperties as LedInputProperties,
)
from PB.recipes.fuchsia.fuchsia.coverage import InputProperties
from PB.recipes.fuchsia.fuchsia.fuchsia import InputProperties as FuchsiaInputProperties

from RECIPE_MODULES.fuchsia import (
    artifacts as artifacts_module,
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    checkout as checkout_module,
    gerrit as gerrit_module,
    git as git_module,
    gsutil as gsutil_module,
    jiri as jiri_module,
    python3 as python3_module,
    raw_result as raw_result_module,
    recipe_testing as recipe_testing_module,
    subbuild as subbuild_module,
    testing as testing_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    file as file_module,
    json as json_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
    swarming as swarming_module,
)
from RECIPE_MODULES.recipe_engine.file import api as file_api


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    artifacts: artifacts_module.API
    build: build_module.API
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    cas_util: cas_util_module.API
    checkout: checkout_module.API
    context: context_module.API
    file: file_module.API
    gerrit: gerrit_module.API
    git: git_module.API
    gsutil: gsutil_module.API
    jiri: jiri_module.API
    json: json_module.API
    path: path_module.API
    platform: platform_module.API
    python3: python3_module.API
    raw_io: raw_io_module.API
    raw_result: raw_result_module.API
    recipe_testing: recipe_testing_module.API
    step: step_module.API
    subbuild: subbuild_module.API
    swarming: swarming_module.API
    testing: testing_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    jiri: jiri_module.TEST_API
    properties: properties_module.TEST_API
    subbuild: subbuild_module.TEST_API
    swarming: swarming_module.TEST_API
    testing: testing_module.TEST_API


PROPERTIES = InputProperties

# The property name for the list of test task ids run by a fuchsia builder.
TASK_IDS_PROPERTY = "test-swarming-task-ids"

# The output property name for the fuchsia.git revision used by the builder.
FUCHSIA_REVISION_PROPERTY = "fuchsia_revision"

COVARGS_LOG_LEVEL = "debug"
COVARGS_OUTPUT_JSON = "covargs-output.json"
CODE_COVERAGE_BUCKET = "code-coverage-data"
CODE_COVERAGE_PATH = "{type}/{host}/{project}/{change}/{bucket}/{builder}/{id}/metadata"
COVERAGE_REPORT_NAME = "index.html"
COVERAGE_DATA_JSON = "coverage.json"
API_COVERAGE_JSON = "api_coverage.json"
SDK_SOURCE_LIST = "sdk_source_set_list.json"
FIDL_API_MAPPING_LIST = "ctf_fidl_mangled_to_api_mapping.json"
PLASA_LIST = "test_coverage_report.plasa.json"

# Version types to pass with the -summary and -llvm-profdata flags for covargs.
CLANG_TYPE = "clang"
RUST_TYPE = "rust"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> RawResult | None:
    # Collect non-fatal errors here to return at the end.
    errors = []

    builder_names: Collection[str] = ()
    if not props.child_build_ids:
        with api.step.nest("get builders to launch") as pres:
            # For CTF coverage, we don't care about the changed files and always
            # want to launch the coverage builders.
            launch_all = props.collect_absolute or props.is_ctf_coverage
            builder_names = builders_by_filetype(
                api, props.coverage_builders, launch_all
            )
            if not builder_names:
                pres.properties["no_builders_collect_coverage"] = True
                message = (
                    "No builders collect coverage for the changed files: no work to do."
                )
                return RawResult(summary_markdown=message, status=common_pb2.SUCCESS)

    # TODO(fxbug.dev/75085): Update/remove list once issues are fixed.
    malformed_tests_allowlist = []

    base_manifest_revision = None
    if api.buildbucket_util.is_tryjob and not props.child_build_ids:
        with api.step.nest("resolve base manifest revision"):
            base_manifest_revision = api.checkout.resolve_base_manifest_revision(
                remote=props.remote,
            )

    build_ids = list(props.child_build_ids)
    if not props.child_build_ids:
        build_ids = get_builds(
            api,
            builder_names,
            affected_tests_only=props.affected_tests_only,
            collect_absolute=props.collect_absolute,
            base_manifest_revision=base_manifest_revision,
        )
    assert build_ids, "failed to get builds"

    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
        base_manifest_revision=base_manifest_revision,
    )

    fuchsia_project = checkout.project("fuchsia", name="get fuchsia revision")
    remote = urlparse(fuchsia_project["remote"])
    fuchsia_commit = common_pb2.GitilesCommit(
        host=remote.hostname,
        project=remote.path.strip("/"),
        id=fuchsia_project["revision"],
        # Assumes that the input triggering ref corresponds to a valid fuchsia
        # ref, which should generally be the case.
        ref=api.buildbucket.build.input.gitiles_commit.ref,
    )

    # Need to run api.build.gen() to generate the tool_paths.json to access the
    # llvm tools and to generate the profile source list for ctf coverage.
    gn_results = api.build.gen(
        checkout=checkout,
        fint_params_path=props.fint_params_path,
    )

    instrumentation_files = [] if props.collect_absolute else checkout.changed_files()
    if props.is_ctf_coverage:
        profile_source_list = api.file.read_json(
            "read profile source list",
            gn_results.build_dir / SDK_SOURCE_LIST,
            test_data=["file1", "file2"],
        )
        # The file paths are relative to the checkout root, but they should
        # either be absolute paths or relative to the build directory, so we
        # append the paths to the checkout root to make them absolute.
        instrumentation_files = [checkout.root_dir / f for f in profile_source_list]

    # Get orchestration_inputs from any build. The artifacts used from here
    # are host tools that should be the same across all builders.
    orchestration_inputs = None
    # Collect ctf_fidl_mangled_to_api_mapping.json for CTF coverage.
    fidl_api_mapping_list = None
    # Collect test_coverage_report.plasa.json for CTF coverage.
    plasa_list = None
    exception_type = api.step.InfraFailure
    testing_skipped = True
    failed_builds_summaries = []
    build_ids_to_labels = {}
    # Configure context of uploaded artifacts to get debug_symbol url.
    api.artifacts.gcs_bucket = props.artifact_gcs_bucket
    summary_files = {CLANG_TYPE: [], RUST_TYPE: []}
    covargs_inputs_tree = api.file.symlink_tree(api.path.mkdtemp("covargs_inputs"))
    builds_to_collect = set(build_ids)
    test_category_cas_digest = {}
    with api.step.nest("process builds"):
        while len(builds_to_collect) > 0:
            builds_to_collect = sorted(builds_to_collect)
            builds = collect_builds(api, builds_to_collect, eager=True)
            for build in builds:
                builds_to_collect.remove(str(build.id))
                skipped_because_unaffected = get_output_property(
                    build, "skipped_because_unaffected"
                )
                affected_tests_no_work = get_output_property(
                    build, "affected_tests_no_work"
                )
                task_ids = get_output_property(build, TASK_IDS_PROPERTY)
                # If skipping all unaffected tests, the build may not have run any
                # tests if there were no affected tests.
                no_tests_run = (
                    props.affected_tests_only
                    and build.status == common_pb2.SUCCESS
                    and (not task_ids or len(list(task_ids)) == 0)
                )
                if (
                    skipped_because_unaffected or affected_tests_no_work or no_tests_run
                ) and not api.recipe_testing.enabled:
                    continue
                testing_skipped = False
                orchestration_inputs_hash = get_output_property(
                    build, api.build.test_orchestration_inputs_property_name(False)
                )
                child_digest = get_output_property(
                    build, api.testing.TEST_CATEGORY_CAS_DIGEST_PROPERTY
                )
                if child_digest:
                    test_category_cas_digest.update(child_digest)
                if not orchestration_inputs_hash:
                    # Only return an InfraFailure if all failures are infra failures.
                    # Otherwise, return a StepFailure.
                    if build.status == common_pb2.FAILURE:
                        exception_type = api.step.StepFailure
                    failed_builds_summaries.append(build.summary_markdown)
                    continue
                if not orchestration_inputs:
                    orchestration_inputs = api.build.download_test_orchestration_inputs(
                        orchestration_inputs_hash
                    )
                # Collect generated sources from all builds.
                if api.path.exists(orchestration_inputs.generated_sources_root):
                    api.python3(
                        "copy generated sources to checkout",
                        [
                            api.resource("copy_sources.py"),
                            "--source_dir",
                            orchestration_inputs.generated_sources_root,
                            "--dest_dir",
                            checkout.root_dir,
                        ],
                    )
                # Collect build-ids.json for all builds.
                build_ids_file = api.path.mkstemp()
                api.artifacts.gcs_bucket = get_output_property(
                    build, "artifact_gcs_bucket"
                )
                api.artifacts.namespace = str(build.id)
                api.artifacts.download(
                    "get build-ids.json",
                    "build-ids.json",
                    build_ids_file,
                )
                build_ids_json = api.file.read_json(
                    "read build-ids.json",
                    build_ids_file,
                    test_data={
                        "malformed_id": "//src/sys/appmgr/integration_tests/logs:log_tests_bin",
                        "valid_id": "//expected/valid/test",
                    },
                )
                build_ids_to_labels.update(build_ids_json)

                # Collect FIDL mapping and PlaSA definition for CTF coverage.
                if props.is_ctf_coverage:
                    if fidl_api_mapping_list is None:
                        fidl_api_mapping_list = download_artifact(
                            api, FIDL_API_MAPPING_LIST, build.id, errors
                        )
                    if plasa_list is None:
                        plasa_list = download_artifact(
                            api, PLASA_LIST, build.id, errors
                        )

                builder = build.builder.builder
                version_type = CLANG_TYPE
                if ".rs" in props.coverage_builders[builder]:
                    version_type = RUST_TYPE
                task_ids = get_output_property(build, TASK_IDS_PROPERTY)
                if not task_ids:
                    continue
                # All tasks should have been completed, so there's no need to have a timeout.
                results = api.swarming.collect(
                    "collect",
                    list(task_ids),
                    output_dir=api.path.mkdtemp("swarming"),
                )
                for result in results:
                    if not result.success:
                        continue
                    assert result.name is not None
                    with api.step.nest(
                        f"process result for {api.testing.shard_name_from_task(result.name)}"
                    ):
                        results_dir = api.testing.extract_test_results(
                            step_name="extract",
                            task_result=result,
                        )
                        summary_files[version_type].append(
                            results_dir / api.testing.TEST_SUMMARY_JSON
                        )
                        covargs_inputs_tree.register_link(
                            target=results_dir,
                            linkname=covargs_inputs_tree.root.joinpath(
                                f"{build.builder.builder}-{api.testing.shard_name_from_task(result.name)}"
                            ),
                        )

    if testing_skipped:
        # TODO(fxbug.dev/119485): Point to fuchsia.dev instead.
        message = (
            "Testing skipped because the change did not affect the build graph. "
            "To run all tests in spite of affected test analysis, see "
            "http://go/fxi-faq#how-do-i-skip-unaffected-test-analysis."
        )
        # Ideally we would also bubble up the "skipped_because_unaffected" and
        # "affected_tests_no_work" properties, but they are difficult to
        # synthesize into a single bool in the multi-build case.
        return RawResult(summary_markdown=message, status=common_pb2.SUCCESS)

    if not orchestration_inputs:
        raise exception_type(
            "\n".join(failed_builds_summaries)
            if failed_builds_summaries
            else "no orchestration inputs found"
        )

    if not summary_files[CLANG_TYPE] and not summary_files[RUST_TYPE]:
        raise api.step.StepFailure("no summary files could be retrieved")

    with api.step.nest("emit fuchsia revision") as pres:
        pres.properties[FUCHSIA_REVISION_PROPERTY] = fuchsia_commit.id

    if test_category_cas_digest:
        with api.step.nest("emit test category cas digest") as pres:
            pres.properties[api.testing.TEST_CATEGORY_CAS_DIGEST_PROPERTY] = (
                test_category_cas_digest
            )

    if not api.buildbucket.build.input.gerrit_changes and commit_already_processed(
        api, fuchsia_commit.id
    ):
        # Make sure not to upload artifacts twice for the same Fuchsia commit,
        # which could lead to conflicts and weird results in the coverage
        # dashboard.
        return RawResult(
            summary_markdown=f"Already ran for Fuchsia commit {fuchsia_commit.id}",
            status=common_pb2.SUCCESS,
        )

    api.artifacts.gcs_bucket = props.artifact_gcs_bucket
    # The covargs tool must be run from the build dir since it deals with
    # relative filepaths to the build dir. The build dir is expected to be
    # "checkout_root/out/not-default" as set in api.build.gen().
    build_dir = "out/not-default"
    abs_build_dir = checkout.root_dir / build_dir
    api.file.ensure_directory("ensure build directory", abs_build_dir)

    # Pre-fetch binaries from GCS to a local .build-id directory for internal builders.
    # This solves the issue where covargs could not use debuginfod url to find
    # unstripped binaries.
    debug_symbol_url = api.artifacts.debug_symbol_url()

    rebased_revision = None
    unrebased_revision = None
    diff_repo = None
    if api.buildbucket.build.input.gerrit_changes:
        gerrit_change = api.buildbucket.build.input.gerrit_changes[0]
        with api.step.nest("resolve coverage diff revisions"):
            try:
                diff_repo = checkout.project_path(
                    gerrit_change.project,
                    name="get patched project path",
                )
            except api.jiri.NoSuchProjectError:
                diff_repo = None
            if diff_repo:
                with api.context(cwd=diff_repo, infra_steps=True):
                    rebased_revision = api.git.rev_parse(
                        "HEAD",
                        step_name="get rebased revision",
                        step_test_data=lambda: cast(
                            raw_io_module.TEST_API, api.raw_io.test_api
                        ).stream_output_text("rebased123"),
                    )
                    change_remote, change_ref = api.gerrit.resolve_change(gerrit_change)
                    api.git.fetch(
                        change_remote,
                        change_ref,
                        step_name="fetch unrebased patchset",
                    )
                    unrebased_revision = api.git.rev_parse(
                        "FETCH_HEAD",
                        step_name="get unrebased revision",
                        step_test_data=lambda: cast(
                            raw_io_module.TEST_API, api.raw_io.test_api
                        ).stream_output_text("unrebased456"),
                    )

    with api.context(cwd=abs_build_dir):
        try:
            process_coverage(
                api=api,
                checkout_root=checkout.root_dir,
                fuchsia_commit=fuchsia_commit,
                covargs_path=orchestration_inputs.covargs,
                summary_files=summary_files,
                debug_symbol_url=debug_symbol_url,
                llvm_profdata={
                    CLANG_TYPE: gn_results.tool("llvm-profdata"),
                    RUST_TYPE: gn_results.tool("llvm-profdata"),
                },
                llvm_cov=gn_results.tool("llvm-cov"),
                gcs_bucket=props.artifact_gcs_bucket,
                build_dir=build_dir,
                covargs_inputs_tree=covargs_inputs_tree,
                instrumentation_files=instrumentation_files,
                build_ids_to_labels=build_ids_to_labels,
                malformed_tests_allowlist=malformed_tests_allowlist,
                is_ctf_coverage=props.is_ctf_coverage,
                fidl_api_mapping_list=fidl_api_mapping_list,
                plasa_list=plasa_list,
                use_authenticated_url=props.use_authenticated_url,
                rebased_revision=rebased_revision,
                unrebased_revision=unrebased_revision,
                diff_repo=diff_repo,
            )
        except Exception as e:
            errors.append(str(e))
        finally:
            covargs_inputs_tree.create_links("create tree of covargs inputs")
            api.cas_util.upload(
                covargs_inputs_tree.root, step_name="upload covargs inputs"
            )
    if errors:
        raise api.step.StepFailure("\n".join(errors))


def get_output_property(build: build_pb2.Build, property_name: str) -> Any:
    property_value = None
    if property_name in build.output.properties:
        property_value = build.output.properties[property_name]
    return property_value


def commit_already_processed(api: DEPS, fuchsia_revision: str) -> bool:
    builds = api.buildbucket.search(
        predicate=builds_service_pb2.BuildPredicate(
            builder=api.buildbucket.build.builder,
            # Don't restrict the status, as there may be an in-progress build
            # with the same revision, or a build may have failed *after*
            # uploading coverage.
        ),
        fields=api.buildbucket.DEFAULT_FIELDS | {"output.properties"},
        step_name="check if commit already processed",
        # If the commit has already been processed then the most recent build
        # should have the commit, but query a bit further back just in case.
        limit=10,
    )
    return any(
        get_output_property(build, FUCHSIA_REVISION_PROPERTY) == fuchsia_revision
        and build.id != api.buildbucket.build.id
        for build in builds
    )


def download_artifact(
    api: DEPS, artifact_name: str, bid: int, errors: list[str]
) -> config_types.Path | None:
    local_path = None
    try:
        local_path = api.path.mkstemp()
        api.artifacts.download(
            f"get {artifact_name}",
            artifact_name,
            local_path,
        )
    except Exception:
        local_path = None
        errors.append(f"{artifact_name} not found from build {bid}")
    return local_path


def get_builds(
    api: DEPS,
    builder_names: Iterable[str],
    affected_tests_only: bool = False,
    collect_absolute: bool = False,
    base_manifest_revision: str | None = None,
) -> list[str]:
    # TODO(fxb/9847): Instead of launching all builds, get existing builds
    # corresponding to same gerrit_change or gitiles_commit.
    builders_to_launch = list(builder_names)
    # launch builders_to_launch
    with api.step.nest("launch builders") as presentation:
        properties = FuchsiaInputProperties(
            affected_tests_only=affected_tests_only,
            # The `coverage_collection` property tells the launched builder that it
            # was launched to collect coverage and should be handled
            # accordingly. For example, coverage builders should not multiply
            # tests or abort early if a task failed. A SELECTIVE type tells the
            # builder to use selective instrumentation if run on a gerrit
            # change.
            coverage_collection=(
                CoverageCollectionType.FULL
                if collect_absolute
                else CoverageCollectionType.SELECTIVE
            ),
        )
        extra_properties = json_format.MessageToDict(
            properties, preserving_proto_field_name=True
        )
        if base_manifest_revision:
            extra_properties["base_manifest_revision"] = base_manifest_revision
        builds = api.subbuild.launch(
            builders_to_launch,
            presentation,
            extra_properties=extra_properties,
            # The coverage recipe doesn't care about whether the coverage
            # builders it launched pass all their tests or not, so it will pass
            # even if the subbuilds fail. So we need to show the subbuilds in
            # Gerrit in order to inform CL authors of test failures.
            hide_in_gerrit=False,
            experiments=api.buildbucket.build.input.experiments,
        )
    return [build.build_id for build in builds.values()]


def collect_builds(
    api: DEPS, build_ids: list[str], eager: bool = False
) -> list[build_pb2.Build]:
    with api.step.nest("collect builds"):
        builds = api.subbuild.collect(build_ids, eager=eager)
        result: list[build_pb2.Build] = []
        for build in builds.values():
            assert build.build_proto is not None
            result.append(build.build_proto)
        return result


def process_coverage(
    api: DEPS,
    checkout_root: config_types.Path,
    fuchsia_commit: common_pb2.GitilesCommit,
    covargs_path: config_types.Path,
    summary_files: Mapping[str, Sequence[config_types.Path]],
    debug_symbol_url: str,
    llvm_profdata: Mapping[str, config_types.Path],
    llvm_cov: config_types.Path,
    gcs_bucket: str,
    build_dir: str,
    covargs_inputs_tree: file_api.SymlinkTree,
    instrumentation_files: Sequence[str | config_types.Path],
    build_ids_to_labels: Mapping[str, str],
    malformed_tests_allowlist: Sequence[str],
    is_ctf_coverage: bool,
    fidl_api_mapping_list: config_types.Path | None = None,
    plasa_list: config_types.Path | None = None,
    use_authenticated_url: bool = False,
    rebased_revision: str | None = None,
    unrebased_revision: str | None = None,
    diff_repo: config_types.Path | None = None,
) -> None:
    output_dir = api.path.cleanup_dir / "coverage"
    report_dir = api.path.cleanup_dir / "metadata"
    temp_dir = api.path.mkdtemp("covargs")
    malformed_output_path = temp_dir / "malformed.txt"

    # TODO(fxbug.dev/86596): Once llvm tools are statically linked, we can just
    # upload the llvm-profdata tool by itself.
    for tool in [covargs_path, llvm_cov]:
        covargs_inputs_tree.register_link(
            target=tool,
            linkname=covargs_inputs_tree.root.joinpath(api.path.basename(tool)),
        )
    for version, tool in llvm_profdata.items():
        covargs_inputs_tree.register_link(
            target=tool,
            linkname=covargs_inputs_tree.root / f"llvm-profdata-{version}",
        )

    build_id_dir: config_types.Path | None = None
    if use_authenticated_url:
        build_id_dir = api.path.mkdtemp("build-id") / ".build-id"

        prefetch_cmd = [
            covargs_path,
            "-prefetch-dir",
            api.path.dirname(build_id_dir),
            "-symbol-server",
            debug_symbol_url,
            "-symbol-cache",
            api.path.cache_dir / "symbol",
            "-llvm-profdata",
            f"{llvm_profdata[RUST_TYPE]}={RUST_TYPE}",
            "-llvm-profdata",
            f"{llvm_profdata[CLANG_TYPE]}={CLANG_TYPE}",
            "-llvm-profdata",
            llvm_profdata[CLANG_TYPE],
        ]
        for version_type, summaries in summary_files.items():
            for summary in summaries:
                prefetch_cmd.extend(["-summary", f"{summary}={version_type}"])
        api.step("prefetch binaries", prefetch_cmd)

    cmd = [
        # For debugging covargs changes, replace `covargs_path` with
        # `api.resource("covargs")` and copy the new covargs into the
        # recipes/fuchsia/coverage.resources directory.
        covargs_path,
        "-level",
        COVARGS_LOG_LEVEL,
        "-json-output",
        api.json.output(
            name=COVARGS_OUTPUT_JSON, leak_to=temp_dir / COVARGS_OUTPUT_JSON
        ),
        "-output-dir",
        output_dir,
        "-llvm-profdata",
        f"{llvm_profdata[RUST_TYPE]}={RUST_TYPE}",
        "-llvm-profdata",
        f"{llvm_profdata[CLANG_TYPE]}={CLANG_TYPE}",
        "-llvm-profdata",
        llvm_profdata[CLANG_TYPE],
        "-llvm-cov",
        llvm_cov,
        "-symbol-cache",
        api.path.cache_dir / "symbol",
        # TODO(phosek): remove this flag when debugging phase is over.
        "-save-temps",
        temp_dir,
        "-report-dir",
        report_dir,
        "-base",
        checkout_root,
        "-compilation-dir",
        checkout_root / build_dir,
        "-malformed-output",
        malformed_output_path,
    ]

    # TODO(gulfem): When debuginfod is supported in internal builders, remove internal
    # builder check, and add debuginfod flags to all coverage builders.
    if not use_authenticated_url:
        cmd.extend(
            [
                "-debuginfod-server",
                api.artifacts.debuginfod_url(),
                "-debuginfod-cache",
                temp_dir / "debuginfod",
            ]
        )
        cmd.extend(["-symbol-server", debug_symbol_url])
    else:
        assert build_id_dir is not None
        cmd.extend(["-build-id-dir", build_id_dir])

    for version_type, summaries in summary_files.items():
        for summary in summaries:
            cmd.extend(["-summary", f"{summary}={version_type}"])
    for instrumentation_file in instrumentation_files:
        cmd.extend(["-src-file", instrumentation_file])

    if is_ctf_coverage:
        cmd.append("-skip-functions=false")

    if rebased_revision and unrebased_revision:
        cmd.extend(
            [
                "-rebased-revision",
                rebased_revision,
                "-unrebased-revision",
                unrebased_revision,
            ]
        )
        if diff_repo and diff_repo != checkout_root:
            cmd.extend(["-diff-repo", diff_repo])

    try:
        api.step("covargs", cmd)
        api.python3(
            "parse api coverage",
            [
                api.resource("parse_api_coverage.py"),
                "--coverage-json",
                temp_dir / COVERAGE_DATA_JSON,
                "--scan-dir",
                checkout_root / build_dir,
                "--output-json",
                temp_dir / API_COVERAGE_JSON,
            ],
        )
    finally:
        # Keep this output property even after debugging phase. The test coverage data
        # pipeline reads the output property `coverage_cas_digest` to fetch the
        # coverage.json file. In particular, the Fuchsia coverage post processor
        # (FPP) uses it to upload absolute and incremental coverage to Zoss, which
        # this recipe no longer does (b/567313126).
        api.cas_util.upload(
            temp_dir,
            step_name="upload temporary files",
            output_property="coverage_cas_digest",
        )

    # Upload the coverage report to the Chromium coverage service.
    if not is_ctf_coverage and not api.buildbucket.build.input.gerrit_changes:
        dst = CODE_COVERAGE_PATH.format(
            type="postsubmit",
            host=fuchsia_commit.host,
            project=fuchsia_commit.project,
            change=fuchsia_commit.id,
            bucket=api.buildbucket.build.builder.bucket,
            builder=api.buildbucket.build.builder.builder,
            id=api.buildbucket.build.id,
        )
        step_result = api.gsutil.rsync(
            name="upload report",
            src=report_dir,
            bucket=CODE_COVERAGE_BUCKET,
            dst=dst,
            recursive=True,
            options={
                "parallel_process_count": api.platform.cpu_count,
                "parallel_thread_count": 1,
            },
            multithreaded=True,
        )
        step_result.presentation.properties.update(
            {
                "coverage_metadata_gs_paths": [dst],
                "mimic_builder_names": [api.buildbucket.build.builder.builder],
                "coverage_gs_bucket": CODE_COVERAGE_BUCKET,
                "coverage_is_presubmit": False,
                "coverage_override_gitiles_commit": True,
                "gitiles_commit_host": fuchsia_commit.host,
                "gitiles_commit_project": fuchsia_commit.project,
                "gitiles_commit_ref": fuchsia_commit.ref,
                "gitiles_commit_id": fuchsia_commit.id,
            }
        )

    # Upload the coverage report to our own bucket.
    # TODO(ihuh): move this into gsutil module/deduplicate this with other GCS logic
    dst = f"builds/{api.buildbucket.build.id}/coverage"
    try:
        # For CTF coverage, upload the test coverage.json to our GCS bucket to
        # be available for postprocessing. Also upload the source list to see
        # which files are missing tests completely and are thus not included in
        # the coverage report.
        if is_ctf_coverage:
            # TODO(ihuh): Output the coverage.json to the output directory instead
            # of the temp directory used for debugging purposes.
            test_coverage = temp_dir / COVERAGE_DATA_JSON
            api.file.move("move test coverage to output dir", test_coverage, output_dir)
            api.file.move(
                "move source list to output dir",
                checkout_root.joinpath(build_dir, SDK_SOURCE_LIST),
                output_dir,
            )
            if fidl_api_mapping_list is not None:
                api.file.move(
                    "move FIDL API mapping list to output dir",
                    fidl_api_mapping_list,
                    output_dir / FIDL_API_MAPPING_LIST,
                )
            if plasa_list is not None:
                api.file.move(
                    "move PlaSA list to output dir",
                    plasa_list,
                    output_dir / PLASA_LIST,
                )
        api.gsutil.upload(
            name="upload coverage",
            src=output_dir,
            bucket=gcs_bucket,
            dst=dst,
            recursive=True,
            gzip_exts=["html"],
            options={
                "parallel_process_count": api.platform.cpu_count,
                "parallel_thread_count": 1,
            },
            multithreaded=True,
            no_clobber=True,
        )
    finally:
        coverage_report_step = api.step.empty("coverage report")
        link = api.gsutil.http_url(
            gcs_bucket,
            api.gsutil.join(dst, COVERAGE_REPORT_NAME),
            unauthenticated_url=not use_authenticated_url,
        )
        coverage_report_step.presentation.links[COVERAGE_REPORT_NAME] = link

    with api.step.nest("check malformed binaries"):
        malformed = api.file.read_text(
            "read malformed binaries",
            malformed_output_path,
        ).splitlines()
        malformed_test_labels = [
            # The labels are in the form of //path/to/target($toolchain). Strip
            # the toolchain to match the labels in the allowlist.
            build_ids_to_labels.get(str(m), "").rsplit("(", 1)[0]
            for m in malformed
        ]
        unexpected_valid_tests = []
        # There are currently no tests in the malformed_tests_allowlist, so the
        # following block won't be covered.
        for test in malformed_tests_allowlist:  # pragma: nocover
            if test in malformed_test_labels:
                malformed_test_labels.remove(test)
                break
            unexpected_valid_tests.append(test)

        if len(malformed_test_labels) > 3:
            step = api.step("malformed test labels", None)
            step.presentation.step_text = "\n".join(malformed_test_labels)
            raise api.step.StepFailure(
                "more than 3 malformed tests. See `malformed test labels` step for full list."
            )
        if malformed_test_labels or unexpected_valid_tests:
            raise api.step.StepFailure(
                f"unexpected malformed tests: {list(malformed_test_labels)!r}\nunexpected valid tests: {list(unexpected_valid_tests)!r}"
            )


def builders_by_filetype(
    api: DEPS,
    builders_to_filetypes: Mapping[str, struct_pb2.ListValue],
    launch_all: bool,
) -> Collection[str]:
    if not api.buildbucket_util.is_tryjob or launch_all:
        return builders_to_filetypes.keys()

    gerrit_change = api.buildbucket.build.input.gerrit_changes[0]
    change_details = api.gerrit.change_details(
        name="get change details",
        change_id=f"{gerrit_change.project}~{gerrit_change.change}",
        host=gerrit_change.host,
        query_params=["ALL_REVISIONS", "ALL_FILES"],
        test_data=cast(json_module.TEST_API, api.json.test_api).output(
            {
                "branch": "main",
                "revisions": {
                    "d4e5f6": {
                        "_number": 3,
                        "ref": "refs/changes/00/100/3",
                        "files": {"file.cc": {}},
                    },
                    "a1b2c3": {
                        "_number": 7,
                        "ref": "refs/changes/00/100/7",
                        "files": {"file.cc": {}, "file.c": {}, "file.h": {}},
                    },
                    "g7h8i9": {
                        "_number": 9,
                        "ref": "refs/changes/00/100/9",
                        "files": {"unsupported": {}},
                    },
                },
            }
        ),
    ).json.output
    patchsets = [
        rev
        for rev in change_details["revisions"].values()
        if rev["_number"] == gerrit_change.patchset
    ]
    assert len(patchsets) == 1
    changed_files = patchsets[0].get("files", {}).keys()
    changed_filetypes = {api.path.splitext(f)[1] for f in changed_files}

    return [
        builder
        for builder, filetypes in builders_to_filetypes.items()
        if changed_filetypes & set(filetypes)
    ]


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    collect_steps = (
        api.step_data(
            "process builds.collect",
            api.swarming.collect(
                [
                    api.swarming.task_result(
                        id="610",
                        name="Linux",
                        outputs=["out/path/to/output/file"],
                    ),
                    api.swarming.task_result(
                        id="710",
                        failure=True,
                        name="QEMU|builder",
                        outputs=["out/path/to/output/file"],
                    ),
                    api.swarming.task_result(
                        id="810",
                        name="QEMU-(2)",
                        outputs=["out/summary.json", "serial_log.txt"],
                    ),
                    api.swarming.task_result(
                        id="910",
                        name="QEMU-(3)",
                        outputs=["out/summary.json"],
                    ),
                ]
            ),
        )
        + api.testing.task_requests_step_data(
            [api.testing.task_request_jsonish()],
            "process builds.download test orchestration inputs.load task requests",
        )
        + api.step_data(
            "process builds.download test orchestration inputs.load triage sources",
            api.file.read_json(["triage/config.triage", "other/triage/config.triage"]),
        )
    )

    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        props = {
            "manifest": "minimal",
            "remote": "https://fuchsia.googlesource.com/manifest",
            "fint_params_path": "fint_params/coverage.textproto",
            "coverage_builders": {
                "coverage-builder": [".cc"],
                "coverage-builder2": [".h", ".c"],
                "coverage-rust-builder": [".rs"],
            },
            "artifact_gcs_bucket": "fuchsia-infra-artifacts",
        }
        props.update(kwargs)
        return api.properties(json_format.ParseDict(props, InputProperties()))

    coverage_build = api.subbuild.ci_build_message(
        build_id=8945511751514863184,
        builder="coverage-builder",
        output_props={
            "artifact_gcs_bucket": "fuchsia-infra-artifacts",
            "test-swarming-task-ids": ["610", "710", "810", "910"],
            "test_orchestration_inputs_digest": "abc",
            "test_category_cas_digest": {
                "sub-builder": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855/0"
            },
        },
        status="SUCCESS",
    )
    coverage_led_build = api.subbuild.ci_build_message(
        builder="coverage-builder",
        output_props={
            "artifact_gcs_bucket": "fuchsia-infra-artifacts",
            "test-swarming-task-ids": ["610", "710", "810", "910"],
            "test_orchestration_inputs_digest": "abc",
        },
        input_props={
            "$recipe_engine/led": {
                "led_run_id": "led/user_example.com/abc123",
            },
        },
        status="SUCCESS",
    )
    coverage_rust_build = api.subbuild.ci_build_message(
        build_id=8945511751514863184,
        builder="coverage-rust-builder",
        output_props={
            "artifact_gcs_bucket": "fuchsia-infra-artifacts",
            "test-swarming-task-ids": ["610", "710", "810", "910"],
            "test_orchestration_inputs_digest": "abc",
        },
        status="SUCCESS",
    )
    coverage_build_without_tasks = api.subbuild.ci_build_message(
        build_id=8945511751514863185,
        builder="coverage-builder2",
        output_props={
            "artifact_gcs_bucket": "fuchsia-infra-artifacts",
            "test_orchestration_inputs_digest": "abc",
        },
        status="SUCCESS",
    )
    coverage_build_with_infra_failure = api.subbuild.ci_build_message(
        build_id=8945511751514863186,
        builder="coverage-builder3",
        status="INFRA_FAILURE",
    )
    coverage_build_with_infra_failure.summary_markdown = "raised infra failure"
    coverage_build_with_failure = api.subbuild.ci_build_message(
        build_id=8945511751514863187,
        builder="coverage-builder4",
        status="FAILURE",
    )
    coverage_build_with_failure.summary_markdown = "failed to build fuchsia"
    coverage_build_with_no_affected_tests = api.subbuild.ci_build_message(
        build_id=8945511751514863188,
        builder="coverage-builder5",
        output_props={
            "affected_tests_no_work": True,
            "test_orchestration_inputs_digest": "abc",
        },
        status="SUCCESS",
    )
    coverage_build_with_skipped_build = api.subbuild.ci_build_message(
        build_id=8945511751514863189,
        builder="coverage-builder6",
        output_props={"skipped_because_unaffected": True},
        status="SUCCESS",
    )

    yield (
        api.buildbucket_util.test("default", tryjob=False)
        + properties()
        + collect_steps
        + api.subbuild.child_build_steps(
            builds=[coverage_build, coverage_build_without_tasks],
            launch_step="launch builders",
            collect_step="process builds.collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "default_ctf",
            tryjob=False,
            status="FAILURE",
        )
        + properties(is_ctf_coverage=True)
        + collect_steps
        + api.subbuild.child_build_steps(
            builds=[coverage_build, coverage_build_without_tasks],
            launch_step="launch builders",
            collect_step="process builds.collect builds",
        )
        + api.step_data(f"process builds.get {FIDL_API_MAPPING_LIST}", retcode=1)
        + api.step_data(f"process builds.get {PLASA_LIST}", retcode=1)
    )

    yield (
        api.buildbucket_util.test(
            "commit_already_processed",
            tryjob=False,
        )
        + properties()
        + collect_steps
        + api.subbuild.child_build_steps(
            builds=[coverage_build, coverage_build_without_tasks],
            launch_step="launch builders",
            collect_step="process builds.collect builds",
        )
        + api.step_data(
            "get fuchsia revision",
            api.jiri.project(
                [
                    {
                        "revision": "abc123",
                        "remote": "https://fuchsia.googlesource.com/fuchsia",
                    }
                ],
            ),
        )
        + api.buildbucket.simulated_search_results(
            [
                build_pb2.Build(
                    id=9813404,
                    output=build_pb2.Build.Output(
                        properties=json_format.ParseDict(
                            {FUCHSIA_REVISION_PROPERTY: "abc123"}, struct_pb2.Struct()
                        )
                    ),
                )
            ],
            step_name="check if commit already processed",
        )
    )

    yield (
        api.buildbucket_util.test("default_led", tryjob=True)
        + properties()
        + api.properties(
            **{
                "$recipe_engine/led": LedInputProperties(
                    led_run_id="led/user_example.com/abc123",
                ),
            }
        )
        + collect_steps
        + api.subbuild.child_build_steps(
            builds=[coverage_led_build, coverage_build_without_tasks],
            launch_step="launch builders",
            collect_step="process builds.collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("led_with_child_build_ids", tryjob=True)
        + properties(
            child_build_ids=["8945511751514863184", "8945511751514863185"],
        )
        + api.properties(
            **{
                "$recipe_engine/led": LedInputProperties(
                    led_run_id="led/user_example.com/abc123",
                ),
            }
        )
        + collect_steps
        + api.buildbucket.simulated_collect_output(
            step_name="process builds.collect builds.collect",
            builds=[coverage_build, coverage_build_without_tasks],
        )
    )

    yield (
        api.buildbucket_util.test("no_test_tasks", tryjob=False, status="FAILURE")
        + properties()
        + api.subbuild.child_build_steps(
            builds=[coverage_build_without_tasks],
            launch_step="launch builders",
            collect_step="process builds.collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "no_orchestration_inputs", tryjob=False, status="FAILURE"
        )
        + properties()
        + api.subbuild.child_build_steps(
            builds=[coverage_build_with_infra_failure, coverage_build_with_failure],
            launch_step="launch builders",
            collect_step="process builds.collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("skipped_testing", tryjob=True, patch_set=3)
        + properties()
        + api.subbuild.child_build_steps(
            builds=[coverage_build_with_no_affected_tests],
            launch_step="launch builders",
            collect_step="process builds.collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("skipped_build", tryjob=True, patch_set=7)
        + properties()
        + api.subbuild.child_build_steps(
            builds=[coverage_build_with_skipped_build],
            launch_step="launch builders",
            collect_step="process builds.collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("unsupported_changed_files", tryjob=True, patch_set=9)
        + properties()
    )

    yield (
        api.buildbucket_util.test(
            "unexpected_malformed_tests", tryjob=False, status="FAILURE"
        )
        + properties()
        + collect_steps
        + api.subbuild.child_build_steps(
            builds=[coverage_rust_build, coverage_build_without_tasks],
            launch_step="launch builders",
            collect_step="process builds.collect builds",
        )
        + api.step_data(
            "check malformed binaries.read malformed binaries",
            api.file.read_text("valid_id"),
        )
    )

    yield (
        api.buildbucket_util.test(
            "too_many_unexpected_malformed_tests", tryjob=False, status="FAILURE"
        )
        + properties()
        + collect_steps
        + api.subbuild.child_build_steps(
            builds=[coverage_build, coverage_build_without_tasks],
            launch_step="launch builders",
            collect_step="process builds.collect builds",
        )
        + api.step_data(
            "process builds.read build-ids.json",
            api.file.read_json(
                {
                    "valid_id": "//expected/valid/test",
                    "valid_id2": "//expected/valid/test2",
                    "valid_id3": "//expected/valid/test3",
                    "valid_id4": "//expected/valid/test4",
                }
            ),
        )
        + api.step_data(
            "check malformed binaries.read malformed binaries",
            api.file.read_text("valid_id\nvalid_id2\nvalid_id3\nvalid_id4"),
        )
    )

    yield (
        api.buildbucket_util.test("collect_absolute", tryjob=True, patch_set=9)
        + properties(collect_absolute=True, use_authenticated_url=True)
        + collect_steps
        + api.subbuild.child_build_steps(
            builds=[coverage_build],
            launch_step="launch builders",
            collect_step="process builds.collect builds",
        )
        + api.step_data(
            "resolve coverage diff revisions.get patched project path",
            api.jiri.project(
                [
                    {
                        "name": "fuchsia",
                        "path": "[START_DIR]/fuchsia",
                        "remote": "https://fuchsia.googlesource.com/fuchsia",
                        "revision": "abc123",
                    }
                ],
            ),
        )
    )

    yield (
        api.buildbucket_util.test("tryjob_unpatched_project", tryjob=True)
        + properties()
        + collect_steps
        + api.subbuild.child_build_steps(
            builds=[coverage_build],
            launch_step="launch builders",
            collect_step="process builds.collect builds",
        )
        + api.step_data(
            "resolve coverage diff revisions.get patched project path",
            api.jiri.project([]),
        )
        + api.step_data(
            "resolve coverage diff revisions.jiri project",
            api.jiri.project([]),
        )
    )
