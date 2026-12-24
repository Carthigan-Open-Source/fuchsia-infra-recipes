# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia and isolating build artifacts."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, ItemsView, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, cast

from google.protobuf import json_format

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.infra.coverage import CoverageCollectionType
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.fuchsia.build import InputProperties
from PB.recipes.fuchsia.fuchsia.spec import Fuchsia

from RECIPE_MODULES.fuchsia import (
    artifact_versioning as artifact_versioning_module,
    artifacts as artifacts_module,
    autocorrelator as autocorrelator_module,
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    checkout as checkout_module,
    cipd_util as cipd_util_module,
    disk_util as disk_util_module,
    gce as gce_module,
    gce_disk_manager as gce_disk_manager_module,
    gerrit as gerrit_module,
    git as git_module,
    gsutil as gsutil_module,
    jiri as jiri_module,
    raw_result as raw_result_module,
    recipe_testing as recipe_testing_module,
    release as release_module,
    sso as sso_module,
    swarming_retry as swarming_retry_module,
    testing as testing_module,
    testing_requests as testing_requests_module,
    testsharder as testsharder_module,
)
from RECIPE_MODULES.fuchsia.build.api import FuchsiaBuildResults
from RECIPE_MODULES.fuchsia.checkout.api import FuchsiaCheckoutResults
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.fuchsia.release.api import ReleaseVersion
from RECIPE_MODULES.fuchsia.testsharder.api import Shard, TestModifier
from RECIPE_MODULES.recipe_engine import (
    bcid_reporter as bcid_reporter_module,
    buildbucket as buildbucket_module,
    context as context_module,
    file as file_module,
    futures as futures_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
    random as random_module,
    raw_io as raw_io_module,
    step as step_module,
    swarming as swarming_module,
)

# These represent the location of the CAS digest in the output of this
# recipe when building SDK archives. Must be kept in sync with sdk.py.
SDK_ARCHIVE_OUTPUT_KEY = "sdk_archive_cas_digest"
MIN_LOCAL_FALLBACK_FREE_GB: float = 250.0
BAZEL_SDK_OUTPUT_KEY = "bazel_sdk_cas_digest"
RULES_FUCHSIA_OUTPUT_KEY = "rules_fuchsia_cas_digest"
# This represents a map of tool name to CAS digest for the tools provided in the
# cas_tools property. Must be kept in sync with sdk.py.
CAS_TOOLS_OUTPUT_KEY = "tools_cas_digests"

RANDOM_TEST_ORDER_IN_SHARDS_SEED_PROPERTY = "random_test_order_in_shards_seed"
RANDOM_TEST_ORDER_IN_SHARDS_FRACTION_PROPERTY = "random_test_order_in_shards_fraction"

# Fraction of builds for which to enable test order randomization.
RANDOMIZE_TEST_ORDER_FRACTION = 0.5

RANDOM_SHARD_PARTITIONING_SEED_PROPERTY = "random_shard_partitioning_seed"
RANDOM_SHARD_PARTITIONING_FRACTION_PROPERTY = "random_shard_partitioning_fraction"

# Fraction of builds for which to enable shard partitioning randomization.
RANDOMIZE_SHARD_PARTITIONING_FRACTION = 0.01


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    artifact_versioning: artifact_versioning_module.API
    artifacts: artifacts_module.API
    autocorrelator: autocorrelator_module.API
    bcid_reporter: bcid_reporter_module.API
    build: build_module.API
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    cas_util: cas_util_module.API
    checkout: checkout_module.API
    cipd_util: cipd_util_module.API
    context: context_module.API
    disk_util: disk_util_module.API
    file: file_module.API
    futures: futures_module.API
    gce: gce_module.API
    gce_disk_manager: gce_disk_manager_module.API
    gerrit: gerrit_module.API
    git: git_module.API
    gsutil: gsutil_module.API
    jiri: jiri_module.API
    json: json_module.API
    path: path_module.API
    properties: properties_module.API
    random: random_module.API
    raw_result: raw_result_module.API
    recipe_testing: recipe_testing_module.API
    release: release_module.API
    sso: sso_module.API
    step: step_module.API
    swarming: swarming_module.API
    swarming_retry: swarming_retry_module.API
    testing: testing_module.API
    testing_requests: testing_requests_module.API
    testsharder: testsharder_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    autocorrelator: autocorrelator_module.TEST_API
    build: build_module.TEST_API
    buildbucket: buildbucket_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    json: json_module.TEST_API
    path: path_module.TEST_API
    properties: properties_module.TEST_API
    random: random_module.TEST_API
    raw_io: raw_io_module.TEST_API
    release: release_module.TEST_API
    testsharder: testsharder_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> RawResult | None:
    api.buildbucket_util.log_input_properties()

    if props.bcid_provenance:
        # Tell the local BCID provenance server (Snoopy) that the task has
        # started, so it associates everything that follows with this build.
        api.bcid_reporter.report_stage("start")

    if props.parent_id:
        # Present a link to make it easier to navigate to the parent's build
        # results page.
        with api.step.nest("parent build") as presentation:
            presentation.links[props.parent_id] = parent_build_url(api, props.parent_id)

    spec = props.spec

    bb_input = api.buildbucket.build.input

    if spec.build.run_tests and not props.parent_id:
        api.step.empty(
            "no parent_id",
            step_text="subbuilds can only be triggered by parent builds",
            status=api.step.INFRA_FAILURE,
        )

    path = None
    use_shared_cache = props.use_shared_cache
    integration_revision = None

    try:
        success = False
        build_failure = False
        checkout_succeeded = False
        cache_key = props.cache_key if props.cache_key else None
        if use_shared_cache:
            try:
                path = api.gce_disk_manager.PD_SSD_CACHE_DIR
                integration_remote = (
                    api.sso.sso_to_https(spec.checkout.remote)
                    if spec.checkout.remote
                    else None
                )
                is_manifest_commit = bool(
                    integration_remote
                    and bb_input.gitiles_commit.id
                    and bb_input.gitiles_commit.host
                    and bb_input.gitiles_commit.project
                    and f"https://{bb_input.gitiles_commit.host}/{bb_input.gitiles_commit.project}"
                    == integration_remote.rstrip("/")
                )
                integration_ref = (
                    bb_input.gitiles_commit.id
                    if is_manifest_commit
                    else (bb_input.gitiles_commit.ref or "refs/heads/main")
                )
                api.gce_disk_manager.mount_shared_cache(
                    "mount shared cache",
                    api.buildbucket.build.builder.builder,
                    cache_key=cache_key,
                    integration_remote=integration_remote,
                    integration_ref=integration_ref,
                )
            except api.step.StepFailure:
                use_shared_cache = False
                path = None
                try:
                    api.gce_disk_manager.cleanup_shared_cache(
                        "cleanup failed shared cache"
                    )
                except api.step.StepFailure:
                    pass
                if not api.buildbucket_util.is_dev_environment:
                    free_gb = api.gce_disk_manager.get_local_free_gb()
                    if free_gb is not None and free_gb < MIN_LOCAL_FALLBACK_FREE_GB:
                        abort_step = api.step.empty(
                            "shared cache mount failed, aborting insufficient local disk fallback"
                        )
                        abort_step.presentation.properties[
                            "shared_cache_mount_failed"
                        ] = True
                        abort_step.presentation.properties["cache_status"] = (
                            "fallback_aborted"
                        )
                        abort_step.presentation.properties["fallback_reason"] = (
                            "mount_failure"
                        )
                        raise api.step.InfraFailure(
                            f"Shared cache mount failed and local disk only has {free_gb:.1f} GiB free "
                            f"(< {MIN_LOCAL_FALLBACK_FREE_GB:.0f} GiB required for clean build fallback)"
                        )
                fallback_step = api.step.empty(
                    "shared cache mount failed, falling back to clean local build"
                )
                fallback_step.presentation.properties["shared_cache_mount_failed"] = (
                    True
                )
                fallback_step.presentation.properties["cache_status"] = "fallback"
                fallback_step.presentation.properties["fallback_reason"] = (
                    "mount_failure"
                )

        try:
            checkout = api.checkout.from_spec(
                spec.checkout,
                use_incremental_cache=spec.build.incremental,
                path=path,
                use_shared_cache=use_shared_cache,
                cache_type=(
                    api.gce_disk_manager.cache_type if use_shared_cache else None
                ),
            )
            checkout_succeeded = True
            integration_revision = checkout.integration_base_revision
            res = build(
                api,
                props,
                spec,
                checkout,
                bb_input,
                use_shared_cache=use_shared_cache,
            )
            success = True
            return res
        except api.step.InfraFailure:
            raise
        except api.step.StepFailure:
            build_failure = True
            raise
    finally:
        # Determine the target path and cache architecture for disk telemetry:
        # - shared_cache: persistent disk mounted at MOUNT_PATH (/mnt/shared-cache)
        # - swarming_cache: incremental build tree in [CACHE]/incremental
        # - clean_build: checkout and build tree in [START_DIR]/fuchsia
        if use_shared_cache:
            arch = "shared_cache"
            target_path = api.gce_disk_manager.MOUNT_PATH
        elif spec.build.incremental:
            arch = "swarming_cache"
            target_path = api.path.cache_dir / "incremental"
        else:
            arch = "clean_build"
            target_path = api.path.start_dir / "fuchsia"

        try:
            api.disk_util.record_usage(
                "record build disk usage",
                target_path,
                architecture=arch,
            )
        except Exception:  # pragma: no cover
            pass

        if use_shared_cache:
            # Preserve sticky metadata on tryjobs across normal CL compile/lint
            # failures (StepFailure) as long as checkout succeeded; infra
            # failures, cancellations, and crashes still clear sticky metadata.
            # Any build that neither preserves a sticky disk nor saves a cache
            # entry (which unmounts and detaches the disk) falls through to
            # cleanup.
            is_tryjob = api.buildbucket_util.is_tryjob
            preserve_sticky = is_tryjob and (
                success
                or (
                    checkout_succeeded
                    and build_failure
                    and not api.build.cache_corrupted
                )
            )
            if preserve_sticky:
                try:
                    # Record status="SUCCESS" so _is_metadata_fresh treats the
                    # disk as clean for reuse even after a CL compile failure.
                    api.gce_disk_manager.record_sticky_metadata(
                        api.buildbucket.build.builder.builder,
                        cache_key=cache_key,
                        status="SUCCESS",
                        integration_revision=integration_revision,
                    )
                except Exception:  # pragma: no cover
                    pass
            elif not is_tryjob and success and not props.shared_cache_read_only:
                try:
                    api.gce_disk_manager.save_cache_entry(
                        "save cache entry",
                        api.buildbucket.build.builder.builder,
                        cache_key=cache_key,
                        snapshots_per_disk=props.shared_cache_snapshots_per_disk,
                        source_disks=props.shared_cache_source_disks,
                    )
                except api.step.StepFailure:  # pragma: no cover
                    pass
            else:
                try:
                    api.gce_disk_manager.clear_sticky_metadata()
                except Exception:  # pragma: no cover
                    pass
                api.gce_disk_manager.cleanup_shared_cache(
                    "cleanup the shared cache", can_fail=True
                )


def build(
    api: DEPS,
    props: InputProperties,
    spec: Fuchsia,
    checkout: FuchsiaCheckoutResults,
    bb_input: build_pb2.Build.Input,
    use_shared_cache: bool = False,
) -> RawResult | None:
    sdk_id = props.parent_id or str(api.buildbucket.build.id)
    cipd_ref = None
    if spec.checkout.is_release_version:
        assert checkout.release_version, "failed to resolve release version"
        with api.step.nest("resolve cipd ref") as presentation:
            sdk_id = str(checkout.release_version)
            cipd_ref = resolve_cipd_ref_to_update(
                api,
                spec.checkout.remote,
                checkout.root_dir / "integration",
                checkout.release_version,
                props.ref_settings,
            )
            if cipd_ref:
                # Consumed by the sdk.py recipe.
                presentation.properties["cipd_ref"] = cipd_ref

    with api.step.nest("got_revision") as presentation:
        presentation.properties[api.checkout.RESULTDB_SOURCES_PROPERTY] = (
            json_format.MessageToDict(checkout.resultdb_sources)
        )
        # Set got_revision to the baseline integration revision for the binary-size
        # Gerrit plugin.
        # TODO(olivernewman): Move this into the checkout recipe module, as it's
        # not specific to this recipe.
        presentation.properties[api.checkout.GOT_REVISION_PROPERTY] = (
            checkout.integration_base_revision
        )
        # Consumed by the sdk.py recipe.
        presentation.properties["sdk_id"] = sdk_id

    # Load test modifiers before building so we can fail fast if the message is
    # malformed, which avoids wasting a build.
    multipliers = []
    build_only = False
    commit_msg = None
    run_all_tests = False
    if bb_input.gerrit_changes:
        with api.step.nest("read commit message") as presentation:
            commit_msg = get_commit_msg(api, bb_input)
            build_only_footer = api.git.read_commit_footer(commit_msg, "Build-Only")
            build_only = bool(build_only_footer and build_only_footer.lower() == "true")
            presentation.properties["build_only"] = build_only
            run_all_tests = bool(
                commit_msg and api.testsharder.should_run_all_tests(commit_msg)
            )
            presentation.properties["run_all_tests"] = run_all_tests
            no_test_exoneration_footer = api.git.read_commit_footer(
                commit_msg, "No-Test-Exoneration"
            )
            if (
                bool(no_test_exoneration_footer)
                and no_test_exoneration_footer.lower() == "true"
            ):
                presentation.properties["no_test_exoneration"] = True
        # Don't skip unaffected tests if collecting absolute coverage or if the
        # commit message says to run all tests.
        if props.coverage_collection == CoverageCollectionType.FULL or run_all_tests:
            spec.test.skip_unaffected_tests = False
        # Don't multiply tests for coverage builders.
        if not props.coverage_collection:
            with api.step.nest("test multipliers") as presentation:
                multipliers = api.testsharder.extract_multipliers(commit_msg)
                presentation.logs["multipliers"] = api.json.dumps(
                    [m.render_to_jsonish() for m in multipliers], indent=2
                )

    # Give SDK subbuilds their own namespaces for upload, so they do not clobber
    # in the case of multiple subbuilds.
    upload_namespace = props.upload_namespace or str(api.buildbucket.build.id)

    if spec.artifact_gcs_bucket:
        checkout.upload_results(spec.artifact_gcs_bucket, namespace=upload_namespace)

    repo_path = None
    if props.perfcompare:
        # Do input checks to catch problems before doing the build.
        assert bb_input.gerrit_changes, (
            "perfcompare mode is for CQ builds only, not CI: no Gerrit changes found"
        )
        project = bb_input.gerrit_changes[0].project
        repo_path = checkout.project_path(project)

    # Determine whether to randomize test ordering, and if so what
    # seed value to use.
    #
    # We are running an A/B experiment to check whether randomizing
    # test ordering affects flakiness, so currently we only apply this
    # to a fraction of builds.
    #
    # To enable reproducibility, we report the seed chosen as an
    # output property and accept it via an input property as an
    # override.
    #
    # Currently, for perfcompare builds, both the "with CL" and
    # "without CL" cases use the same seed. That is fairer given that
    # perfcompare's use of runs_per_shard is not yet able to
    # re-randomize the ordering for each run of a shard, given that
    # the randomization is done in the subbuild.
    with api.step.nest("choose test order randomization seed") as presentation:
        if RANDOM_TEST_ORDER_IN_SHARDS_SEED_PROPERTY in api.properties:
            seed_value = api.properties[RANDOM_TEST_ORDER_IN_SHARDS_SEED_PROPERTY]
        else:
            if api.random.random() < RANDOMIZE_TEST_ORDER_FRACTION:
                # Keep seeds to within 32 bits because that is more
                # JSON-friendly.
                seed_value = api.random.randrange(1, 2**31)
            else:
                # This value of 0 tells testsharder to use its original
                # non-randomized ordering. (We considered reporting
                # None/null in the output property for this case, but
                # Buildbucket currently does not allow output properties to
                # have the null JSON value, though recipe tests do not
                # catch that.)
                seed_value = 0
            # Report the experiment fraction as an output property to
            # make it easier to track which fractions have been used.
            presentation.properties[RANDOM_TEST_ORDER_IN_SHARDS_FRACTION_PROPERTY] = (
                RANDOMIZE_TEST_ORDER_FRACTION
            )
        presentation.properties[RANDOM_TEST_ORDER_IN_SHARDS_SEED_PROPERTY] = seed_value
    random_order_in_shards_seed = seed_value

    with api.step.nest("choose shard partitioning randomization seed") as presentation:
        if RANDOM_SHARD_PARTITIONING_SEED_PROPERTY in api.properties:
            seed_value = api.properties[RANDOM_SHARD_PARTITIONING_SEED_PROPERTY]
        else:
            if api.random.random() < RANDOMIZE_SHARD_PARTITIONING_FRACTION:
                # Keep seeds to within 32 bits because that is more
                # JSON-friendly.
                seed_value = api.random.randrange(1, 2**31)
            else:
                # This value of 0 tells testsharder to use its original
                # non-randomized partitioning. (We considered reporting
                # None/null in the output property for this case, but
                # Buildbucket currently does not allow output properties to
                # have the null JSON value, though recipe tests do not
                # catch that.)
                seed_value = 0
            # Report the experiment fraction as an output property to
            # make it easier to track which fractions have been used.
            presentation.properties[RANDOM_SHARD_PARTITIONING_FRACTION_PROPERTY] = (
                RANDOMIZE_SHARD_PARTITIONING_FRACTION
            )
        presentation.properties[RANDOM_SHARD_PARTITIONING_SEED_PROPERTY] = seed_value
    random_shard_partitioning_seed = seed_value

    try:
        with api.autocorrelator.context(
            ci_base_commit=checkout.integration_base_revision,
            ignore_skipped_build=True,
        ):
            res = run_build_steps(
                api,
                props,
                spec,
                upload_namespace,
                checkout,
                multipliers,
                random_order_in_shards_seed=random_order_in_shards_seed,
                random_shard_partitioning_seed=random_shard_partitioning_seed,
                sdk_id=sdk_id,
                cipd_ref=cipd_ref,
                without_cl=False,
                use_shared_cache=use_shared_cache,
            )
            if res:
                return res

        if spec.build.sdk_subbuild:
            # Note that this will upload the snapshot to a location different
            # from the path that api.fuchsia copied it to. This uses a path
            # based on the hash of the SDK artifact, not based on the hash of
            # the snapshot itself. Clients can use this to find the snapshot
            # used to build a specific SDK artifact.
            with api.step.nest("upload jiri snapshot"):
                snapshot_file = api.path.cleanup_dir / "jiri.snapshot"
                with api.context(cwd=checkout.root_dir):
                    api.jiri.snapshot(snapshot_file)
                api.gsutil.upload(
                    bucket="fuchsia-snapshots",
                    src=snapshot_file,
                    dst=sdk_id,
                    link_name="jiri.snapshot",
                    name="upload jiri.snapshot",
                )
    except api.step.StepFailure as exc:
        if (
            spec.checkout.do_not_rebase_patch
            and api.buildbucket_util.is_tryjob
            and api.autocorrelator.AUTOCORRELATOR_HEADER not in exc.reason
        ):
            exc.reason += (
                "\n\n*This builder does not rebase on top of HEAD, which may have "
                "caused the above failure. If it looks unrelated to your CL, try "
                "rebasing the CL and relaunching the builder.*"
            )
        if "..." not in exc.reason:
            exc.reason = api.buildbucket_util.summary_message(
                exc.reason,
                "See full failure message in step details.",
                escape_markdown=False,
            )
        raise exc

    if props.perfcompare:
        with api.step.nest("build without CL"):
            # Unapply the topmost Git commit that was applied from Gerrit.  If
            # the CQ is testing a stack of multiple CLs from Gerrit, the other
            # CLs are left applied.
            # TODO(mseaborn): This does not handle cases where the CL had a
            # Depends-on footer that caused multiple projects to be patched.
            with api.context(cwd=repo_path):
                api.git.raw_checkout(
                    step_name='git checkout of "without CL" revision',
                    # Check out a branch rather than a detached HEAD when
                    # re-syncing via Jiri so `jiri update` does not reset
                    # the repo back to `JIRI_HEAD` if `HEAD^` differs from it
                    # (e.g. with CL stacks or `do_not_rebase_patch`).
                    branch=f"jiri_workaround_branch_without_cl_{api.buildbucket.build.id}",
                    ref="HEAD^",
                )
            # Re-sync projects and CIPD packages against the local `HEAD^`
            # manifests.
            checkout.sync_local_manifests()
            run_build_steps(
                api,
                props,
                spec,
                upload_namespace + "_without_cl",
                checkout,
                multipliers,
                random_order_in_shards_seed=random_order_in_shards_seed,
                random_shard_partitioning_seed=random_shard_partitioning_seed,
                sdk_id=sdk_id,
                cipd_ref=cipd_ref,
                without_cl=True,
                use_shared_cache=use_shared_cache,
            )


def run_build_steps(
    api: DEPS,
    props: InputProperties,
    spec: Fuchsia,
    upload_namespace: str,
    checkout: FuchsiaCheckoutResults,
    modifiers: list[TestModifier],
    random_order_in_shards_seed: int,
    random_shard_partitioning_seed: int,
    sdk_id: str,
    cipd_ref: str | None,
    without_cl: bool,
    use_shared_cache: bool = False,
) -> RawResult | None:
    build_results = api.build.with_options(
        checkout,
        spec.build.fint_params_path,
        allow_dirty=without_cl,
        # Setting collect_coverage to true tells the build to use selective
        # instrumentation if run on a gerrit change. Otherwise it will do a
        # fully instrumented build. Thus, we only want to set it to true when
        # collecting selective coverage and not when collecting full coverage.
        collect_coverage=props.coverage_collection == CoverageCollectionType.SELECTIVE,
        incremental=spec.build.incremental,
        use_shared_cache=use_shared_cache,
        sdk_id=sdk_id,
        artifact_gcs_bucket=spec.artifact_gcs_bucket,
        timeout_secs=spec.build.timeout_secs or 90 * 60,
        upload_namespace=upload_namespace,
        run_all_tests=not spec.test.skip_unaffected_tests,
        use_sandboxing=spec.build.enable_sandboxing,
        product_bundle_override=spec.test.product_bundle_override,
        bazel_sdk_name=spec.build.bazel_sdk_name,
        testsharder_params_path=spec.test.testsharder_params_path,
        # Skip building if run_tests=True and there are no tests to run.
        # This will cause the build to raise an exception because it would
        # be very bad if a builder that was meant to run tests stopped
        # running tests, so we want a noisy failure.
        #
        # Any builder that has a legitimate reason for not running tests
        # should set `run_tests=False`. Builders that set `allow_no_tests`
        # still build so they at least catch build failures.
        skip_build_if_no_tests=spec.build.run_tests and not spec.test.allow_no_tests,
    )

    had_input_multipliers = bool(modifiers)
    no_tests_to_run = False

    with api.step.nest("check if build skipped") as presentation:
        presentation.properties["skipped_because_unaffected"] = not build_results
        if not build_results:
            return
        # Used by ManagedOS.
        presentation.properties["target_arch"] = build_results.set_metadata.target_arch

    # In perfcompare mode, we want each test to run a predictable number
    # of times, regardless of the files being changed.
    use_affected_tests = not props.perfcompare

    # For simplicity we pass them into testsharder.execute() even if use_affected_tests
    # is False; initialize them here so we can do that.
    affected_tests = []
    affected_tests_max_attempts = 0

    if spec.build.run_tests and not without_cl:
        build_results.report_zbi_size()
        affected_tests = build_results.affected_tests
        no_work = build_results.no_work and spec.test.skip_unaffected_tests
        # The orchestrator recipe checks this property to determine whether to
        # skip testing.
        with api.step.nest("record affected_tests_no_work") as presentation:
            presentation.properties["affected_tests_no_work"] = no_work
        if no_work:
            return RawResult(
                summary_markdown=(
                    "Testing will be skipped because the change did not affect the build graph."
                ),
                status=common_pb2.SUCCESS,
            )
        max_attempts_per_test = 1
        if not spec.test.retry_task_on_test_failure:
            max_attempts_per_test = (
                spec.test.max_attempts or api.swarming_retry.DEFAULT_MAX_ATTEMPTS
            )
        affected_tests_max_attempts = max_attempts_per_test
        if (
            use_affected_tests
            and affected_tests
            and not spec.test.retry_task_on_test_failure
        ):
            # Set max_attempts for unaffected tests from the spec.
            max_attempts_per_test = (
                spec.test.max_attempts_per_test or max_attempts_per_test
            )
        if use_affected_tests or not spec.test.retry_task_on_test_failure:
            # Add a default modifier to set max attempts for any other tests.
            modifiers.append(
                api.testsharder.TestModifier(
                    name="*",
                    total_runs=-1,
                    max_attempts=max_attempts_per_test,
                )
            )

    # When perfcompare is enabled `run_build_steps` is run twice in a single builder execution, so
    # disable artifact reporting the second time to prevent artifact duplication preflight check
    # errors.
    report_assembly_artifact_versions = not without_cl
    cas_digests = {}
    with api.step.nest(
        "publish assembly artifacts"
        if spec.build.assembly_artifacts_cipd_package
        else "validate assembly artifacts"
    ) as presentation:
        # TODO(https://fxbug.dev/444527284): Remove this block once all possible
        # `checkout.release_version` predeclared to MOS.
        # This is noop for `snap_branch` versions, but ensures artifact registration doesn't
        # fail for teamfood/f-branches, which would otherwise crash this recipe.
        if report_assembly_artifact_versions and spec.checkout.is_release_version:
            result = api.artifact_versioning.register_version(
                repository="fuchsia",
                previous_version=None,
                version=str(checkout.release_version),
                dryrun=False,
                suppress_errors=True,
            )
            if result.retcode == 0:
                # Warn that the upstream artifact versioning server won't have version history for
                # `checkout.release_version`.
                api.step.empty(
                    f"version {checkout.release_version} was not reported by a branch cut builder",
                    status=api.step.INFRA_FAILURE,
                    raise_on_failure=False,
                )

        tree = api.cipd_util.hardlink_tree(api.path.mkdtemp("assembly-artifacts"))
        # TODO(fxbug.dev/111162): Migrate to artifactory CIPD/CAS upload
        # manifests.
        for dest, source in build_results.cipd_assembly_artifacts(
            # If we're going to upload to CIPD, then the manifests must have
            # been built. Otherwise it's ok for them to not have been built, but
            # if a manifest was built then all the files it references must also
            # have been built.
            missing_ok=not spec.build.assembly_artifacts_cipd_package,
        ).items():
            tree.register_link(source, tree.root / dest)
        # Unconditionally create links to validate that the assembly artifacts
        # manifest contents are valid even if we're not going to upload to CIPD.
        tree.create_links("create links")
        if spec.build.assembly_artifacts_cipd_package:
            publish_tree(
                api,
                checkout,
                spec,
                spec.build.assembly_artifacts_cipd_package,
                tree.root,
                cas_digests,
                cipd_ref,
            )

        if spec.platform_artifacts_cipd_path:
            with api.step.nest("publish platform artifacts to CIPD") as presentation:
                publish_tree(
                    api,
                    checkout,
                    spec,
                    spec.platform_artifacts_cipd_path,
                    build_results.platform_artifacts,
                    cas_digests,
                    cipd_ref,
                    report_assembly_artifact_versions,
                )

        def filter_artifacts(
            artifacts: Mapping[str, Mapping[str, Any]], cipd_prefix: str
        ) -> ItemsView[str, Any]:
            """Filters the `artifacts` according to where it is being uploaded
            to using `cipd_prefix`. Public artifacts should only be uploaded to
            'fuchsia/' cipd packages. Internal artifacts should only be
            uploaded to `fuchsia_internal/` cipd packages.

            Returns:
                A view into a map of artifact name to artifact path
            """
            filtered = {}
            is_internal_cipd = cipd_prefix.startswith("fuchsia_internal/")
            for artifact_name, artifact in artifacts.items():
                if is_internal_cipd == artifact["internal"]:
                    filtered[artifact_name] = artifact["path"]
            return filtered.items()

        if spec.board_cipd_prefix:
            for board_name, board_path in filter_artifacts(
                build_results.boards, spec.board_cipd_prefix
            ):
                with api.step.nest(
                    f"publish board to CIPD: {board_name}"
                ) as presentation:
                    publish_tree(
                        api,
                        checkout,
                        spec,
                        "%s/%s" % (spec.board_cipd_prefix.rstrip("/"), board_name),
                        board_path,
                        cas_digests,
                        cipd_ref,
                        report_assembly_artifact_versions,
                    )

        if spec.product_cipd_prefix:
            for product_name, product_path in filter_artifacts(
                build_results.products, spec.product_cipd_prefix
            ):
                with api.step.nest(
                    f"publish product to CIPD: {product_name}"
                ) as presentation:
                    publish_tree(
                        api,
                        checkout,
                        spec,
                        "%s/%s" % (spec.product_cipd_prefix.rstrip("/"), product_name),
                        product_path,
                        cas_digests,
                        cipd_ref,
                        report_assembly_artifact_versions,
                    )

        if spec.board_input_bundle_set_cipd_prefix:
            for (
                bib_set_name,
                bib_set_path,
            ) in filter_artifacts(
                build_results.board_input_bundle_sets,
                spec.board_input_bundle_set_cipd_prefix,
            ):
                with api.step.nest(
                    f"publish board input bundle sets to CIPD: {bib_set_name}"
                ) as presentation:
                    publish_tree(
                        api,
                        checkout,
                        spec,
                        "%s/%s"
                        % (
                            spec.board_input_bundle_set_cipd_prefix.rstrip("/"),
                            bib_set_name,
                        ),
                        bib_set_path,
                        cas_digests,
                        cipd_ref,
                        report_assembly_artifact_versions,
                    )

        if spec.product_input_bundle_cipd_prefix:
            for (
                pib_name,
                pib_path,
            ) in filter_artifacts(
                build_results.product_input_bundles,
                spec.product_input_bundle_cipd_prefix,
            ):
                with api.step.nest(
                    f"publish product input bundles to CIPD: {pib_name}"
                ) as presentation:
                    publish_tree(
                        api,
                        checkout,
                        spec,
                        "%s/%s"
                        % (
                            spec.product_input_bundle_cipd_prefix.rstrip("/"),
                            pib_name,
                        ),
                        pib_path,
                        cas_digests,
                        cipd_ref,
                        report_assembly_artifact_versions,
                    )

        if spec.partitions_cipd_prefix:
            for partitions_name, partitions_path in filter_artifacts(
                build_results.partitions, spec.partitions_cipd_prefix
            ):
                with api.step.nest(
                    f"publish partitions to CIPD: {partitions_name}"
                ) as presentation:
                    # Materialize symlinks, since partitions config directory
                    # artifacts are absolute symlinks that will point outside
                    # of pkg root.
                    tree = api.cipd_util.hardlink_tree(
                        api.path.mkdtemp(partitions_name)
                    )
                    tree.register_link(partitions_path, tree.root / "pkg")
                    tree.create_links("create links")
                    publish_tree(
                        api,
                        checkout,
                        spec,
                        "%s/%s"
                        % (spec.partitions_cipd_prefix.rstrip("/"), partitions_name),
                        tree.root / "pkg",
                        cas_digests,
                        cipd_ref,
                    )

    if cas_digests:
        with api.step.nest("set cas_digests output property") as presentation:
            presentation.properties["cas_digests"] = cas_digests

    # In SDK subbuild mode, upload SDK archive and ninja targets to CAS.
    if spec.build.sdk_subbuild:
        upload_paths = []
        for archive in build_results.gn_results.sdk_archives:
            api.path.mock_add_paths(archive)
            # TODO(fxbug.dev/92108): It will be safe to assume all archives are
            # built after sdk builders are migrated to build the high-level sdk
            # archives target.
            if api.path.exists(archive):
                upload_paths.append(archive)
        if upload_paths:
            sdk_archive_digest = api.cas_util.upload(
                # Assumes all SDK archives are in the same directory.
                upload_paths[0].parent,
                upload_paths,
                step_name="upload sdk archives to CAS",
            )
            api.step.active_result.presentation.properties[SDK_ARCHIVE_OUTPUT_KEY] = (
                sdk_archive_digest
            )

        with api.step.nest("upload bazel sdk to cas") as presentation:
            upload_dir = api.path.mkdtemp("bazel-sdk") / "upload-sdk"
            api.path.mock_add_paths(build_results.bazel_sdk_path)
            if api.path.exists(build_results.bazel_sdk_path):
                api.file.copytree(
                    f"materialize symlinks for {build_results.bazel_sdk_path}",
                    build_results.bazel_sdk_path,
                    upload_dir,
                    # Don't preserve symlinks, replace them with copies of their
                    # target files.
                    symlinks=False,
                )

                # Remove OWNERS files, which may be present because part of the
                # Bazel SDK is a symlink back into the checkout. Including
                # OWNERS files in the SDK would disrupt downstream consumers
                # who also use OWNERS files.
                api.file.rmglob("remove OWNERS file", upload_dir, "**/OWNERS")

                bazel_sdk_digest = api.cas_util.upload(upload_dir)
                presentation.properties[BAZEL_SDK_OUTPUT_KEY] = bazel_sdk_digest

        with api.step.nest("upload rules_fuchsia to cas") as presentation:
            upload_dir = api.path.mkdtemp("rules-fuchsia") / "upload-rules-fuchsia"
            api.path.mock_add_paths(build_results.rules_fuchsia_path)
            if api.path.exists(build_results.rules_fuchsia_path):
                api.file.copytree(
                    f"materialize symlinks for {build_results.rules_fuchsia_path}",
                    build_results.rules_fuchsia_path,
                    upload_dir,
                    # Don't preserve symlinks, replace them with copies of their
                    # target files.
                    symlinks=False,
                )

                # Remove OWNERS files, which are present in the fuchsia tree and
                # can cause issues with downstream consumers.
                api.file.rmglob("remove OWNERS file", upload_dir, "**/OWNERS")

                rules_fuchsia_digest = api.cas_util.upload(upload_dir)
                presentation.properties[RULES_FUCHSIA_OUTPUT_KEY] = rules_fuchsia_digest

    if props.cas_tools:
        tools_cas_digests = {}
        for tool in props.cas_tools:
            tool_path = build_results.tool(tool)
            tools_cas_digests[tool] = api.cas_util.upload(
                tool_path.parent,
                [tool_path],
                step_name=f"upload {tool} to CAS",
            )
        api.step.active_result.presentation.properties[CAS_TOOLS_OUTPUT_KEY] = (
            tools_cas_digests
        )

    # Must be set before testing_requests.task_requests() is called.
    api.artifacts.gcs_bucket = spec.artifact_gcs_bucket
    api.artifacts.namespace = upload_namespace

    if spec.test.test_on_gce and spec.build.run_tests:
        api.gce.prepare_uefi_disk(
            build_results.tool("make-fuchsia-vol"),
            build_results.build_dir,
            build_results.product_bundles,
            build_results.product_bundle_name,
            build_results.set_metadata.target_arch,
        )

    bb_input = api.buildbucket.build.input

    # If the user didn't specifically request multipliers, testsharder
    # may still have produced them. In that case don't report anything.
    should_report_multipliers = had_input_multipliers

    with early_gce_image_creation(
        api,
        props,
        spec,
        bb_input,
        build_results,
        upload_namespace,
        should_report_multipliers,
    ) as (
        buildbucket_build,
        should_report_multipliers,
        gce_priority_destinations,
        on_priority_uploaded,
    ):
        # Uploading artifacts to GCS doesn't depend on test sharding or task
        # request construction, so run it in the background to take the shorter
        # of the two off the critical path.
        upload_artifacts_future = None
        if spec.artifact_gcs_bucket:
            upload_artifacts_future = api.futures.spawn_immediate(
                build_results.upload_artifacts,
                sign_artifacts=spec.build.sign_artifacts,
                report_provenance=props.bcid_provenance,
                priority_destinations=gce_priority_destinations,
                on_priority_uploaded=on_priority_uploaded,
            )

        if spec.build.run_tests:
            if buildbucket_build is None:
                buildbucket_build, should_report_multipliers = (
                    resolve_buildbucket_build(
                        api, props, bb_input, should_report_multipliers
                    )
                )

            build_url = parent_build_url(api, props.parent_id)

            shards = api.testsharder.execute(
                "create test shards",
                testsharder_path=build_results.tool("testsharder"),
                build_dir=build_results.build_dir,
                checkout_dir=checkout.root_dir,
                params_file=checkout.root_dir / spec.test.testsharder_params_path,
                modifiers=modifiers,
                use_affected_tests=use_affected_tests,
                affected_tests=affected_tests,
                affected_tests_max_attempts=affected_tests_max_attempts,
                # Only run affected tests when collecting incremental coverage.
                affected_only=bool(props.affected_tests_only and affected_tests),
                skip_unaffected_tests=(
                    spec.test.skip_unaffected_tests
                    and use_affected_tests
                    # Recipe and integration changes can impact tests in ways that
                    # aren't encompassed by affected tests analysis, so we should
                    # run all tests on such changes.
                    and not checkout.contains_integration_patch
                    and not api.recipe_testing.enabled
                ),
                test_on_gce=spec.test.test_on_gce,
                random_order_in_shards_seed=random_order_in_shards_seed,
                random_shard_partitioning_seed=random_shard_partitioning_seed,
                # In perfcompare mode, only report testsharder_stats for the
                # "with CL" build, not for the "without CL" pass.
                report_stats=not without_cl,
            )

            if bb_input.gerrit_changes and should_report_multipliers:
                gerrit_change = bb_input.gerrit_changes[0]
                report_multipliers(api, shards, gerrit_change, build_url)

            shards_to_run = [s for s in shards if not s.should_skip]
            # Only check this on the main pass. In perfcompare mode, a CL that adds
            # the first test would have no tests on the without-CL pass, and
            # setting the property then would skip testing the CL entirely.
            if not shards_to_run and spec.test.allow_no_tests and not without_cl:
                no_tests_to_run = True
                # The orchestrator recipe checks this property to determine whether
                # to skip testing.
                with api.step.nest("no tests to run") as presentation:
                    presentation.properties[api.build.NO_TESTS_TO_RUN_PROPERTY] = True
            else:
                with api.step.nest("construct task requests"):
                    task_requests = api.testing_requests.task_requests(
                        shards_to_run, build_results, buildbucket_build, spec.test
                    )

                orchestration_inputs = (
                    api.build.test_orchestration_inputs_from_build_results(
                        build_results,
                        task_requests,
                        shards,
                        include_generated_sources=any(
                            v in build_results.set_metadata.variants
                            for v in [
                                "coverage",
                                "coverage-rust",
                                "coverage-cts",
                                "profile",
                            ]
                        ),
                    )
                )
                orchestration_inputs_digest = orchestration_inputs.upload()
                dest_property = api.build.test_orchestration_inputs_property_name(
                    without_cl
                )
                with api.step.nest("emit orchestration_inputs_hash") as presentation:
                    presentation.properties[dest_property] = orchestration_inputs_digest

        # The coverage data pipeline depends on this test_category_cas_digest output
        # property to locate and download the test category metadata. Note: this is
        # only used for coverage builders which do not run perfcompare builds, so we
        # don't need a dynamic property name.
        if props.coverage_collection:
            with api.step.nest("upload test category metadata to CAS") as presentation:
                temp_dir = api.path.mkdtemp("category_metadata_upload")
                metadata_dir = temp_dir / "test_category"
                api.file.ensure_directory("create metadata directory", metadata_dir)
                files_to_upload = False

                target_metadata_path = build_results.build_dir / "target_metadata.json"
                api.path.mock_add_paths(target_metadata_path)
                if api.path.exists(target_metadata_path):
                    api.file.copy(
                        "copy target_metadata.json",
                        target_metadata_path,
                        metadata_dir / "target_metadata.json",
                    )
                    files_to_upload = True

                testing_metadata_matches = api.file.glob_paths(
                    "glob testing_metadata.json",
                    build_results.build_dir,
                    "*/obj/tools/devshell/python/test-category/testing_metadata.json",
                )
                if testing_metadata_matches:
                    # We expect only one testing_metadata.json file to be found.
                    match = testing_metadata_matches[0]
                    api.file.copy(
                        "copy testing_metadata.json",
                        match,
                        metadata_dir / "testing_metadata.json",
                    )
                    files_to_upload = True

                if files_to_upload:
                    digest = api.cas_util.upload(temp_dir, step_name="upload")
                    presentation.properties[
                        api.testing.TEST_CATEGORY_CAS_DIGEST_PROPERTY
                    ] = {api.buildbucket.build.builder.builder: digest}

        if upload_artifacts_future:
            upload_artifacts_future.result()
            if props.bcid_provenance:
                api.bcid_reporter.report_stage("upload-complete")

    # This property refers to the location of assembly manifest file of this
    # build stored in GCS. It is used by size checker in future builds to
    # compute size diff between the two builds.
    if spec.build.report_binary_sizes:
        with api.step.nest("set assembly_manifest_url property") as presentation:
            presentation.properties["assembly_manifest_url"] = (
                api.artifacts.assembly_manifest_url()
            )

    if spec.build.report_binary_sizes:
        build_results.report_binary_sizes()
    if spec.build.report_binary_sizes and spec.build.size_diff_ci_bucket:
        # Run this check as late as possible to increase the odds that a
        # baseline CI build is found.
        build_results.diff_product_size(
            api.sso.sso_to_https(spec.checkout.remote),
            checkout.integration_base_revision,
            spec.build.size_diff_ci_bucket,
            ci_builder=spec.build.size_diff_ci_builder,
        )
        build_results.check_size_creep(
            api.sso.sso_to_https(spec.checkout.remote),
            checkout.integration_base_revision,
            spec.build.size_diff_ci_bucket,
            ci_builder=spec.build.size_diff_ci_builder,
            gerrit_changes=bb_input.gerrit_changes,
            size_creep_label=spec.build.size_creep_label,
        )

    # Run this last so that we still run a size diff even if the budgets have gone over.
    if spec.build.check_size_budgets:
        build_results.check_size_budgets()

    if no_tests_to_run:
        return RawResult(
            summary_markdown=(
                "Build succeeded but there are no tests to run. This is allowed "
                "because the builder sets `allow_no_tests`."
            ),
            status=common_pb2.SUCCESS,
        )


@contextlib.contextmanager
def early_gce_image_creation(
    api: DEPS,
    props: InputProperties,
    spec: Fuchsia,
    bb_input: build_pb2.Build.Input,
    build_results: FuchsiaBuildResults,
    upload_namespace: str,
    should_report_multipliers: bool,
) -> Iterator[
    tuple[
        build_pb2.Build | None,
        bool,
        tuple[str, ...],
        Callable[[], None] | None,
    ]
]:
    if not (
        spec.test.test_on_gce and spec.build.run_tests and spec.artifact_gcs_bucket
    ):
        yield None, should_report_multipliers, (), None
        return

    # Resolve buildbucket_build before spawning upload_artifacts_future so
    # swarming_task_id is ready as soon as disk.tar.gz finishes uploading.
    buildbucket_build, should_report_multipliers = resolve_buildbucket_build(
        api, props, bb_input, should_report_multipliers
    )
    gce_disk_destination = api.gce.uefi_disk_destination(
        build_results.build_dir,
        build_results.product_bundles,
        upload_namespace,
    )
    priority_destinations = (gce_disk_destination,) if gce_disk_destination else ()
    swarming_task_id = api.buildbucket.backend_task_id_from_build(buildbucket_build)
    ready_chan = api.futures.make_channel()
    signaled = False
    canceled = False

    def signal_gce_disk_uploaded() -> None:
        if not canceled:
            nonlocal signaled
            signaled = True
            ready_chan.put(True)

    def create_gce_image() -> None:
        ready_chan.get()
        api.gce.create_image(
            spec.test.gce_mediator.endpoint,
            spec.test.gce_mediator.cloud_project,
            build_results.build_dir,
            build_results.product_bundles,
            swarming_task_id,
            spec.artifact_gcs_bucket,
            upload_namespace,
            arch=build_results.set_metadata.target_arch,
        )

    # Spawn at the top-level step stack so "create GCE image" is not nested
    # under "upload artifacts" when signaled by signal_gce_disk_uploaded().
    gce_image_future = api.futures.spawn_immediate(create_gce_image)
    completed = False
    try:
        yield (
            buildbucket_build,
            should_report_multipliers,
            priority_destinations,
            signal_gce_disk_uploaded,
        )
        completed = True
    finally:
        if not (completed and signaled):
            canceled = True
            gce_image_future.cancel()

    if signaled:
        gce_image_future.result()


def resolve_buildbucket_build(
    api: DEPS,
    props: InputProperties,
    bb_input: build_pb2.Build.Input,
    should_report_multipliers: bool,
) -> tuple[build_pb2.Build, bool]:
    if props.parent_id.isdigit():
        # Use parent build so that testing task requests refer to
        # that build, which actually orchestrates testing.
        buildbucket_build = api.buildbucket.get(int(props.parent_id))
        # If it's a try build, the parent build will not have its
        # gitiles_commit populated (it's populated at runtime by
        # recipe_wrapper, but that doesn't change the input values stored in
        # Buildbucket). But the commit will have been passed through to the
        # subbuild via the Buildbucket ScheduleBuild API, so we can get it
        # from the current build.
        buildbucket_build.input.gitiles_commit.CopyFrom(bb_input.gitiles_commit)
    else:
        # When the parent was launched by led, it's not possible to retrieve
        # the parent build, so we fall back to using our own build.
        # This is technically incorrect and any tests that rely on having
        # correct buildbucket metadata may fail when run via led. Ideally
        # we wouldn't have any tests that knew about buildbucket, but
        # for now this is OK since none of those tests run in recipes CQ,
        # which uses led to test recipes changes.
        buildbucket_build = api.buildbucket.build
        if not props.comment_led:
            should_report_multipliers = False
    return buildbucket_build, should_report_multipliers


def publish_tree(
    api: DEPS,
    checkout: FuchsiaCheckoutResults,
    spec: Fuchsia,
    pkg_name: str,
    root_dir: config_types.Path,
    cas_digests: dict[str, str],
    cipd_ref: str | None,
    report_artifact_version: bool = False,
) -> None:
    # Upload to CIPD for releases, otherwise upload to CAS such that it
    # may be used by downstream presubmits.
    if spec.checkout.is_release_version:
        api.cipd_util.upload_package(
            pkg_name=pkg_name,
            pkg_root=root_dir,
            refs=[cipd_ref] if cipd_ref else [],
            metadata=[("version", str(checkout.release_version))],
            search_tag={
                "git_revision": checkout.integration_base_revision,
                "version": str(checkout.release_version),
            },
        )

        # If an artifact name is passed for versioning, register it with the
        # update server.
        if report_artifact_version:
            api.artifact_versioning.register_artifact(
                repository="fuchsia",
                version=str(checkout.release_version),
                artifact_src=root_dir,
                artifact_dest=pkg_name,
                artifact_tag=f"version:{str(checkout.release_version)}",
                dryrun=False,
                aliases=["_latest"] if cipd_ref == "latest" else None,
            )
    else:
        cas_digest = api.cas_util.upload(root_dir)
        cas_digests[pkg_name] = cas_digest

        # Preflight the artifact to validate metadata early and catch any
        # artifact name collisions.
        if report_artifact_version:
            api.artifact_versioning.register_artifact_preflight(
                repository="fuchsia",
                artifact_src=root_dir,
            )


def parent_build_url(api: DEPS, parent_id: str) -> str:
    if parent_id.isdigit():
        return f"https://ci.chromium.org/b/{parent_id}"
    return f"https://ci.chromium.org/swarming/task/{api.swarming.task_id}?server={api.buildbucket.backend_hostname}"


def get_commit_msg(api: DEPS, bb_input: build_pb2.Build.Input) -> str:
    """Gets the commit message for a gerrit change from Gerrit."""
    gerrit_change = bb_input.gerrit_changes[0]
    # We query Gerrit for change details instead of reading from the checkout
    # because the triggering repo might not be present in the checkout, in the
    # case of recipes presubmit builds.
    # ALL_COMMITS and ALL_REVISIONS query parameters are needed so we can
    # retrieve the commit messages for older patchsets if the build was
    # triggered on a non-current patchset.
    details = api.gerrit.change_details(
        "get change details",
        change_id=str(gerrit_change.change),
        query_params=["ALL_COMMITS", "ALL_REVISIONS"],
        host=gerrit_change.host,
        max_attempts=3,
        test_data=cast(recipe_test_api.RecipeTestApi, api.json.test_api).output(
            {
                "current_revision": "123abc",
                "revisions": {
                    "123abc": {
                        "_number": gerrit_change.patchset or 1,
                        "commit": {"message": "commit message"},
                    }
                },
            }
        ),
    ).json.output

    target_revision = None
    if gerrit_change.patchset:
        for revision in details.get("revisions", {}).values():
            if revision.get("_number") == gerrit_change.patchset:
                target_revision = revision
                break

    if not target_revision:
        current_sha = details.get("current_revision")
        target_revision = details.get("revisions", {}).get(current_sha)

    if target_revision:
        return target_revision.get("commit", {}).get("message", "")
    return ""


def report_multipliers(
    api: DEPS,
    shards: Iterable[Shard],
    gerrit_change: common_pb2.GerritChange,
    build_url: str,
) -> None:
    has_multiplier_shards = False
    for shard in shards:
        # A multiplier shard will start with "multiplied:".
        # TODO(fxb/51896): Remove dependency on shard name.
        if shard.name.startswith("multiplied:"):
            has_multiplier_shards = True
            break
    if has_multiplier_shards:
        messages = api.gerrit.change_details(
            "get message details",
            host=gerrit_change.host,
            change_id=f"{gerrit_change.project}~{gerrit_change.change}",
            test_data=cast(recipe_test_api.RecipeTestApi, api.json.test_api).output(
                {
                    "messages": [
                        {
                            "message": f"{multiplier_comment(gerrit_change.patchset)} See tryjobs.",
                        }
                    ]
                }
            ),
        ).json.output["messages"]
        for message in messages:
            if multiplier_comment(gerrit_change.patchset) in message["message"]:
                api.step(
                    f"multiplier comment already set for patchset {gerrit_change.patchset}",
                    None,
                )
                return
        set_gerrit_comment(
            api,
            "report multiplier shards",
            gerrit_change,
            f"{multiplier_comment(gerrit_change.patchset)} Click the following link for more details: {build_url}",
            tag="autogenerated:fuchsia-build",
        )


def multiplier_comment(patchset: int) -> str:
    return f"At least one builder created multiplier shards on patchset {patchset}."


def set_gerrit_comment(
    api: DEPS,
    step_name: str,
    gerrit_change: common_pb2.GerritChange,
    message: str,
    tag: str | None = None,
) -> None:
    try:
        api.gerrit.set_review(
            step_name,
            str(gerrit_change.change),
            message=message,
            test_data=cast(recipe_test_api.RecipeTestApi, api.json.test_api).output({}),
            tag=tag,
        )
    except api.step.StepFailure:
        # Comment failures shouldn't fail the build.
        pass


def resolve_cipd_ref_to_update(
    api: DEPS,
    remote: str,
    integration_repo: config_types.Path,
    release_version: ReleaseVersion,
    ref_settings: Iterable[InputProperties.RefSetting],
) -> str | None:
    for settings in ref_settings:
        rev = api.git.get_remote_branch_head(
            api.sso.sso_to_https(remote), settings.branch
        )
        if not rev:  # The branch does not exist.
            continue  # pragma: no cover
        with api.context(cwd=integration_repo):
            api.git.fetch("origin", refspec=rev)
        branch_release_versions = api.release.get_release_versions(
            ref=rev, repo_path=integration_repo
        )
        if release_version in branch_release_versions:
            return settings.update_ref
    return None  # pragma: no cover


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    # We rely on the buildbucket test API using this same
    # ID for ci_build_message and the builds returned by get().
    default_parent_id = str(api.buildbucket.ci_build_message().id)

    def properties(
        sdk_subbuild: bool = False,
        run_tests: bool = True,
        catapult_dashboard_master: str | None = None,
        catapult_dashboard_bot: str | None = None,
        perf_publish_multi_device_builder: bool = False,
        max_attempts_per_test: int = 0,
        retry_task_on_test_failure: bool = False,
        gce_mediator: Fuchsia.Test.GCEMediator | None = None,
        skip_unaffected_tests: bool = False,
        size_diff_ci_bucket: str | None = None,
        size_creep_label: str | None = None,
        test_on_gce: bool = False,
        build_timeout_secs: int = 0,
        parent_id: str = default_parent_id,
        is_release_version: bool = False,
        do_not_rebase_patch: bool = False,
        product_bundle_override: str | None = None,
        allow_no_tests: bool = False,
        incremental: bool = False,
        sign_artifacts: bool = False,
        **kwargs: Any,
    ) -> recipe_test_api.TestData:
        test_spec = None
        if run_tests:
            test_spec = Fuchsia.Test(
                swarming_expiration_timeout_secs=10 * 60,
                swarming_io_timeout_secs=5 * 60,
                swarming_grace_period_secs=30,
                botanist_grace_period_secs=60,
                default_service_account="service_account",
                test_on_gce=test_on_gce,
                catapult_dashboard_master=catapult_dashboard_master,
                catapult_dashboard_bot=catapult_dashboard_bot,
                perf_publish_multi_device_builder=perf_publish_multi_device_builder,
                max_attempts_per_test=max_attempts_per_test,
                retry_task_on_test_failure=retry_task_on_test_failure,
                gce_mediator=gce_mediator,
                skip_unaffected_tests=skip_unaffected_tests,
                enable_sandboxing=True,
                product_bundle_override=product_bundle_override,
                allow_no_tests=allow_no_tests,
                testsharder_params_path="testsharder_params/core.textproto",
            )
        return api.properties(
            InputProperties(
                parent_id=parent_id,
                spec=Fuchsia(
                    checkout=Fuchsia.Checkout(
                        project="integration",
                        manifest="minimal",
                        remote="https://fuchsia.googlesource.com/manifest",
                        is_release_version=is_release_version,
                        do_not_rebase_patch=do_not_rebase_patch,
                    ),
                    build=Fuchsia.Build(
                        run_tests=run_tests,
                        sdk_subbuild=sdk_subbuild,
                        incremental=incremental,
                        sign_artifacts=sign_artifacts,
                        timeout_secs=build_timeout_secs,
                        fint_params_path="fint_params/core.textproto",
                        report_binary_sizes=True,
                        check_size_budgets=True,
                        size_diff_ci_bucket=size_diff_ci_bucket,
                        size_creep_label=size_creep_label,
                        assembly_artifacts_cipd_package="fuchsia/assembly-inputs/core.x64",
                        enable_sandboxing=True,
                    ),
                    test=test_spec,
                    artifact_gcs_bucket="fuchsia-infra-artifacts",
                    platform_artifacts_cipd_path="fuchsia/assembly/platform/foo-arch",
                    board_cipd_prefix="fuchsia/assembly/boards",
                    product_cipd_prefix="fuchsia/assembly/products",
                    board_input_bundle_set_cipd_prefix="fuchsia/assembly/board_input_bundles",
                    product_input_bundle_cipd_prefix="fuchsia/assembly/product_input_bundles",
                    partitions_cipd_prefix="fuchsia/assembly/partitions",
                ),
                **kwargs,
            )
        )

    def fint_set_metadata(**kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("product", "products/core.gni")
        kwargs.setdefault("board", "boards/x64.gni")
        return dict(**kwargs)

    integration_remote = "https://fuchsia.googlesource.com/integration"

    def test(
        name: str,
        status: str = "SUCCESS",
        tryjob: bool = True,
        commit_msg: str = "commit message",
        mock_commit_msg: bool = True,
        **kwargs: Any,
    ) -> recipe_test_api.TestData:
        ret = api.buildbucket_util.test(name, tryjob=tryjob, status=status, **kwargs)
        if tryjob and mock_commit_msg:
            ret += api.step_data(
                "read commit message.get change details",
                api.json.output(
                    {
                        "current_revision": "123abc",
                        "revisions": {
                            "123abc": {
                                "_number": 7,
                                "commit": {"message": commit_msg},
                            }
                        },
                    }
                ),
            )

        return ret

    yield (
        test("default", tryjob=False, experiments=["use_ffx_test"])
        + properties(
            run_tests=True,
            product_bundle_override="other_product.board",
        )
        + api.build.fint_set_artifacts(metadata=fint_set_metadata(variants=["profile"]))
        + api.build.create_shards()
    )

    yield (
        test("bcid_provenance", tryjob=False)
        + properties(run_tests=False, bcid_provenance=True)
        + api.post_process(
            post_process.MustRun,
            "snoop: report_stage",
            "upload artifacts.report provenance",
            "snoop: report_stage (2)",
        )
    )

    yield (
        test("use_shared_cache", tryjob=False)
        + properties(
            run_tests=True,
            use_shared_cache=True,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/cache/.jiri_root"),
            api.path.cast_to_path("/mnt/shared-cache/cache/integration/.git"),
        )
        + api.build.create_shards()
    )

    yield (
        test("use_shared_cache_with_cache_key", tryjob=False)
        + properties(
            run_tests=True,
            use_shared_cache=True,
            cache_key="board=x64/product=core/variants=asan",
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/cache/.jiri_root"),
            api.path.cast_to_path("/mnt/shared-cache/cache/integration/.git"),
        )
        + api.build.create_shards()
    )

    yield (
        test("use_shared_cache_ci_only", tryjob=False)
        + properties(
            run_tests=True,
            use_shared_cache=True,
            shared_cache_source_disks=1,
            shared_cache_snapshots_per_disk=1,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/cache/.jiri_root"),
            api.path.cast_to_path("/mnt/shared-cache/cache/integration/.git"),
        )
        + api.build.create_shards()
    )

    yield (
        test("use_shared_cache_build_failure", tryjob=False, status="FAILURE")
        + properties(
            run_tests=True,
            use_shared_cache=True,
        )
        + api.step_data("build.ninja", retcode=1)
    )

    yield (
        test("use_shared_cache_ci_read_only", tryjob=False)
        + properties(
            run_tests=True,
            use_shared_cache=True,
            shared_cache_read_only=True,
            cache_key="board=x64/product=core/variants=asan",
        )
        + api.build.create_shards()
        + api.post_process(
            post_process.MustRun,
            "mount shared cache.mount cache directory",
            "cleanup the shared cache",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "mount shared cache.check sticky cache reuse",
            "save cache entry",
            "record sticky shared cache metadata.write disk metadata",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test(
            "use_shared_cache_tryjob_build_failure_preserves_sticky",
            tryjob=True,
            status="FAILURE",
        )
        + properties(
            run_tests=True,
            use_shared_cache=True,
        )
        + api.step_data("build.ninja", retcode=1)
        + api.build.fint_build_artifacts(
            failure_summary="FAILED: foo.o\nerror: compile error"
        )
        + api.post_process(post_process.MustRun, "record sticky shared cache metadata")
        + api.post_process(post_process.DoesNotRun, "cleanup the shared cache")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test(
            "use_shared_cache_tryjob_ninja_cycle_heals_and_preserves_sticky",
            tryjob=True,
        )
        + properties(
            run_tests=True,
            incremental=True,
            use_shared_cache=True,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/cache/out/not-default/.ninja_deps")
        )
        + api.step_data("build.ninja", retcode=1)
        + api.build.fint_build_artifacts(
            failure_summary="ninja: error: dependency cycle: a -> b -> a"
        )
        + api.step_data(
            "build.read fint build artifacts (2)",
            api.file.read_proto(api.build.fint_build_artifacts_proto()),
        )
        + api.build.create_shards()
        + api.post_process(post_process.MustRun, "build.remove stale .ninja_deps")
        + api.post_process(
            post_process.MustRun, "build.ninja (retry without .ninja_deps)"
        )
        + api.post_process(post_process.MustRun, "record sticky shared cache metadata")
        + api.post_process(
            post_process.DoesNotRun, "build.incremental cache corrupted; purging"
        )
        + api.post_process(post_process.DoesNotRun, "cleanup the shared cache")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test(
            "use_shared_cache_tryjob_ninja_cycle_persists_clears_sticky",
            tryjob=True,
            status="FAILURE",
        )
        + properties(
            run_tests=True,
            incremental=True,
            use_shared_cache=True,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/cache/out/not-default/.ninja_deps")
        )
        + api.step_data("build.ninja", retcode=1)
        + api.build.fint_build_artifacts(
            failure_summary="ninja: error: dependency cycle: a -> b -> a"
        )
        + api.step_data("build.ninja (retry without .ninja_deps)", retcode=1)
        + api.step_data(
            "build.read fint build artifacts (2)",
            api.file.read_proto(
                api.build.fint_build_artifacts_proto(
                    failure_summary="ninja: error: dependency cycle: a -> b -> a"
                )
            ),
        )
        + api.post_process(post_process.MustRun, "build.remove stale .ninja_deps")
        + api.post_process(post_process.MustRun, "cleanup the shared cache")
        + api.post_process(post_process.MustRun, "remove disk sticky metadata")
        + api.post_process(
            post_process.DoesNotRun, "record sticky shared cache metadata"
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test(
            "use_shared_cache_tryjob_infra_failure_clears_sticky",
            tryjob=True,
            status="INFRA_FAILURE",
        )
        + properties(
            run_tests=True,
            use_shared_cache=True,
        )
        + api.step_data(
            "build.ensure build directory exists",
            retcode=1,
        )
        + api.post_process(
            post_process.DoesNotRun, "record sticky shared cache metadata"
        )
        + api.post_process(post_process.MustRun, "remove disk sticky metadata")
        + api.post_process(post_process.MustRun, "cleanup the shared cache")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("use_shared_cache_mount_failure_fallback", tryjob=False)
        + properties(
            run_tests=True,
            use_shared_cache=True,
        )
        + api.step_data("mount shared cache.mount cache directory", retcode=1)
        + api.build.create_shards()
    )

    yield (
        test("use_shared_cache_mount_timeout_fallback", tryjob=False)
        + properties(
            run_tests=True,
            use_shared_cache=True,
        )
        + api.step_data(
            "mount shared cache.mount cache directory",
            times_out_after=601,
        )
        + api.step_data(
            "mount shared cache.mount clean cache directory",
            retcode=1,
        )
        + api.step_data(
            "mount shared cache.mount clean cache directory (retry 1)",
            retcode=1,
        )
        + api.step_data(
            "mount shared cache.mount clean cache directory (retry 2)",
            retcode=1,
        )
        + api.step_data("cleanup failed shared cache", retcode=1)
        + api.build.create_shards()
    )

    yield (
        test("use_shared_cache_tryjob_clean_mount_fallback", tryjob=True)
        + properties(
            run_tests=True,
            use_shared_cache=True,
        )
        + api.step_data("mount shared cache.mount cache directory", retcode=1)
        + api.step_data("mount shared cache.mount clean cache directory", retcode=1)
        + api.build.create_shards()
        + api.post_process(
            post_process.MustRun,
            "mount shared cache.mount clean cache directory (retry 1)",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "shared cache mount failed, falling back to clean local build",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test(
            "use_shared_cache_mount_failure_insufficient_local_disk_infra_failure",
            tryjob=False,
            status="INFRA_FAILURE",
        )
        + properties(
            run_tests=True,
            use_shared_cache=True,
        )
        + api.step_data("mount shared cache.mount cache directory", retcode=1)
        + api.step_data("mount shared cache.mount clean cache directory", retcode=1)
        + api.step_data(
            "mount shared cache.mount clean cache directory (retry 1)",
            retcode=1,
        )
        + api.step_data(
            "mount shared cache.mount clean cache directory (retry 2)",
            retcode=1,
        )
        + api.step_data(
            "check local disk free space",
            api.raw_io.stream_output_text(
                "Filesystem 1024-blocks Used Available Capacity Mounted on\n"
                "/dev/sda1 104857600 52428800 52428800 50% /\n"
            ),
        )
        + api.post_process(
            post_process.DoesNotRun,
            "shared cache mount failed, falling back to clean local build",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "cleanup the shared cache",
        )
        + api.post_process(
            post_process.PropertyEquals,
            "cache_status",
            "fallback_aborted",
        )
        + api.post_process(
            post_process.PropertyEquals,
            "shared_cache_mount_failed",
            True,
        )
        + api.post_process(
            post_process.PropertyEquals,
            "disk_cache_architecture",
            "clean_build",
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            r"Shared cache mount failed and local disk only has 50\.0 GiB free",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test(
            "use_shared_cache_mount_failure_dev_skips_local_disk_check",
            tryjob=False,
            bucket="global.dev.ci",
        )
        + properties(
            run_tests=True,
            use_shared_cache=True,
        )
        + api.step_data("mount shared cache.mount cache directory", retcode=1)
        + api.step_data("mount shared cache.mount clean cache directory", retcode=1)
        + api.step_data(
            "mount shared cache.mount clean cache directory (retry 1)",
            retcode=1,
        )
        + api.step_data(
            "mount shared cache.mount clean cache directory (retry 2)",
            retcode=1,
        )
        + api.build.create_shards()
        + api.post_process(
            post_process.DoesNotRun,
            "check local disk free space",
        )
        + api.post_process(
            post_process.MustRun,
            "shared cache mount failed, falling back to clean local build",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("use_shared_cache_disk_usage_failure", tryjob=False)
        + properties(
            run_tests=True,
            use_shared_cache=True,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/cache/.jiri_root"),
            api.path.cast_to_path("/mnt/shared-cache/cache/integration/.git"),
        )
        + api.step_data("record build disk usage", retcode=1)
        + api.build.create_shards()
        + api.post_process(post_process.StepWarning, "record build disk usage")
        + api.post_process(
            post_process.StepTextEquals,
            "record build disk usage",
            "Failed to query disk usage",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("use_shared_cache_save_entry_failure", tryjob=False)
        + properties(
            run_tests=True,
            use_shared_cache=True,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/cache/.jiri_root"),
            api.path.cast_to_path("/mnt/shared-cache/cache/integration/.git"),
        )
        + api.step_data("save cache entry.create cache entry", retcode=1)
        + api.build.create_shards()
        + api.post_process(post_process.StepWarning, "save cache entry")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("use_shared_cache_save_entry_timeout", tryjob=False)
        + properties(
            run_tests=True,
            use_shared_cache=True,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/cache/.jiri_root"),
            api.path.cast_to_path("/mnt/shared-cache/cache/integration/.git"),
        )
        + api.step_data(
            "save cache entry.create cache entry",
            times_out_after=451,
        )
        + api.build.create_shards()
        + api.post_process(post_process.StepWarning, "save cache entry")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("swarming_incremental_cache", tryjob=False)
        + properties(
            run_tests=True,
            incremental=True,
        )
        + api.build.fint_set_artifacts(metadata=fint_set_metadata())
        + api.build.create_shards()
        + api.post_process(
            post_process.PropertyEquals,
            "disk_cache_architecture",
            "swarming_cache",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("non_numeric_parent_id", tryjob=False)
        + properties(parent_id="not-a-number", run_tests=True)
        + api.build.create_shards()
    )

    yield (
        test("subbuild_no_parent_id", status="INFRA_FAILURE", mock_commit_msg=False)
        + properties(run_tests=True, parent_id="")
    )

    # Test the case where the test spec includes fields that enable uploading
    # to the Catapult performance dashboard.
    yield (
        test("catapult_dashboard_upload_enabled", tryjob=False)
        + properties(
            run_tests=True,
            catapult_dashboard_master="example.fuchsia.global.ci",
            catapult_dashboard_bot="example-core.x64-nuc",
            perf_publish_multi_device_builder=True,
        )
        + api.build.create_shards()
    )

    yield (
        test("default_cq", tryjob=True)
        + properties(
            size_diff_ci_bucket="ci",
            size_creep_label="Size-Review",
            run_tests=True,
            max_attempts_per_test=5,
            build_timeout_secs=120 * 60,
            skip_unaffected_tests=True,
        )
        + api.build.create_shards()
        + api.step_data(
            "check size creep.diff ci",
            api.json.output(
                {
                    "component_diffs": [
                        {
                            "name": "componentA",
                            "baseline_size": 16,
                            "size": 32,
                            "size_diff": 16,
                            "budget": 48,
                            "creep_budget": 8,
                            "budget_exceeded": False,
                            "creep_budget_exceeded": True,
                        },
                    ],
                    "creep_budget_exceeded": True,
                    "baseline_build_id": 123456,
                }
            ),
        )
        + api.step_data(
            "check size creep.get change details",
            api.json.output(
                {
                    "labels": {
                        "Size-Review": {
                            "approved": {
                                "email": "size-approver@google.com",
                            }
                        },
                    },
                }
            ),
        )
    )

    yield (
        test("collect_absolute_coverage", tryjob=True)
        + properties(
            run_tests=True,
            skip_unaffected_tests=True,
            coverage_collection=CoverageCollectionType.FULL,
        )
        + api.build.create_shards()
        + api.step_data(
            "upload test category metadata to CAS.glob testing_metadata.json",
            api.file.glob_paths(
                [
                    "host_x64/obj/tools/devshell/python/test-category/testing_metadata.json"
                ]
            ),
        )
    )

    yield (
        test("collect_selective_coverage", tryjob=True)
        + properties(
            run_tests=True,
            skip_unaffected_tests=True,
            coverage_collection=CoverageCollectionType.SELECTIVE,
        )
        + api.build.create_shards()
        + api.step_data(
            "upload test category metadata to CAS.glob testing_metadata.json",
            api.file.glob_paths(
                [
                    "host_x64/obj/tools/devshell/python/test-category/testing_metadata.json"
                ]
            ),
        )
    )

    # Test that max_attempts_per_test is ignored if no affected tests are
    # detected and default within-task attempts will be set to 1 if
    # retry_task_on_test_failure is set to True.
    yield (
        test("default_cq_no_affected_retry_task_on_test_failure", tryjob=True)
        + properties(
            run_tests=True,
            # This field will be ignored if no affected tests are detected.
            max_attempts_per_test=5,
            # This will cause default within-task attempts to be 1.
            retry_task_on_test_failure=True,
        )
        + api.build.fint_build_artifacts(affected_tests=[])
        + api.build.create_shards()
    )

    yield (
        test("skip_if_unaffected", tryjob=True)
        + properties(
            skip_unaffected_tests=True,
        )
        + api.build.fint_set_artifacts(skip_build=True, metadata=fint_set_metadata())
    )

    yield (
        test("affected_tests_no_work", tryjob=True)
        + properties(skip_unaffected_tests=True)
        + api.build.fint_build_artifacts(build_not_affected=True)
    )

    yield (
        test(
            "default_multipliers",
            tryjob=True,
            commit_msg="Foo\n\nMultiply: foo_tests: 123",
            # Values chosen to match source_info so that we trigger the test
            # multipliers code path.
            project="integration",
            git_repo=integration_remote,
        )
        + properties(run_tests=True, coverage_collection=CoverageCollectionType.NONE)
        + api.build.create_shards(with_multipliers=True)
        + api.step_data(
            "get message details",
            api.json.output(
                {
                    "messages": [
                        {
                            "message": multiplier_comment(-1),
                        }
                    ]
                }
            ),
        )
        + api.step_data("report multiplier shards", retcode=1)
        + api.post_process(post_process.MustRun, "upload test orchestration inputs")
    )

    yield (
        test(
            "run_all_tests",
            tryjob=True,
            commit_msg="Foo\n\nRun-All-Tests: True\nMultiply: foo_tests: 123",
            # Values chosen to match source_info so that we trigger the
            # run-all-tests code path.
            project="integration",
            git_repo=integration_remote,
        )
        + properties(run_tests=True)
        + api.build.fint_set_artifacts(
            skip_build=True,
            metadata=fint_set_metadata(),
        )
        + api.build.create_shards(with_multipliers=True)
        # The default test data has the multiplier comment for the current
        # patchset already in the messages for the change, so we shouldn't set
        # any more multiplier comments.
        + api.post_process(post_process.DoesNotRun, "report multiplier shards")
        + api.post_process(post_process.MustRun, "upload test orchestration inputs")
        + api.post_process(post_process.PropertyEquals, "run_all_tests", True)
    )

    yield (
        test("sdk", tryjob=False)
        + properties(
            run_tests=False,
            sdk_subbuild=True,
            is_release_version=True,
            cas_tools=["tool1", "tool2"],
            ref_settings=[{"branch": "refs/heads/foo", "update_ref": "foo"}],
        )
        + api.release.ref_to_release_version(
            "releases/0.20191018.0.1", nesting="checkout.resolve release version"
        )
        + api.step_data(
            "resolve cipd ref.get release versions on h3ll0",
            api.raw_io.stream_output_text(
                "\n".join(
                    [
                        "releases/0.20191018.0.1",
                        "releases/0.20191018.0.2",
                    ]
                )
            ),
        )
        + api.build.fint_build_artifacts()
    )

    yield (
        test(
            "cq_perfcompare",
            tryjob=True,
            repo="third_party/example_repo",
        )
        # This seed is chosen so that random_test_order_in_shards_seed
        # gets enabled (random() value < 0.001).
        + api.random.seed(1514)
        + properties(
            run_tests=True,
            max_attempts_per_test=5,
            perfcompare=True,
        )
        + api.build.create_shards()
        + api.build.create_shards(nesting="build without CL")
    )

    # Verify that in perfcompare mode, testsharder_stats is reported from the
    # "with CL" build and not overwritten by the "without CL" build.
    yield (
        test(
            "cq_perfcompare_testsharder_stats",
            tryjob=True,
            repo="third_party/example_repo",
        )
        + properties(
            run_tests=True,
            perfcompare=True,
        )
        + api.build.create_shards()
        + api.build.create_shards(nesting="build without CL")
        + api.step_data(
            "create test shards",
            api.json.output(
                {"longest_shard_duration_secs": 123}, name="testsharder_stats"
            ),
        )
        + api.step_data(
            "build without CL.create test shards",
            api.json.output(
                {"longest_shard_duration_secs": 456}, name="testsharder_stats"
            ),
        )
        + api.post_process(
            post_process.PropertyEquals,
            api.testsharder.TESTSHARDER_STATS_PROPERTY,
            {"longest_shard_duration_secs": 123},
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test(
            "cq_perfcompare_allow_no_tests_without_cl",
            tryjob=True,
            repo="third_party/example_repo",
        )
        + properties(
            run_tests=True,
            perfcompare=True,
            allow_no_tests=True,
        )
        + api.build.create_shards()
        + api.testsharder.execute("build without CL.create test shards", shards=[])
    )

    yield (
        test("test_on_gce", tryjob=False)
        + properties(
            run_tests=True,
            gce_mediator=Fuchsia.Test.GCEMediator(
                endpoint="gcem-endpoint", cloud_project="gcem-cloud-project"
            ),
            test_on_gce=True,
        )
        + api.build.create_shards()
    )

    gce_disk_entry = {
        "source": "[START_DIR]/fuchsia/out/not-default/path/to/product_bundle/disk.raw",
        "destination": "builds/8945511751514863184/product_bundles/core.x64/disk.tar.gz",
        "compress": True,
        "signed": True,
        "sparse": True,
        "tar_header": {
            "Format": 8,
            "Name": "disk.raw",
            "Mode": 0o666,
            "Size": 111,
        },
    }
    gce_zbi_entry = {
        "source": "[START_DIR]/fuchsia/out/not-default/fuchsia.zbi",
        "destination": "builds/8945511751514863184/images/fuchsia.zbi",
    }

    def assert_gce_priority_upload_and_order(check: Any, steps: Any) -> None:
        disk_cmd = steps["upload artifacts.upload priority artifacts"].cmd
        check("-pkey" in disk_cmd)
        disk_manifest = json.loads(disk_cmd[disk_cmd.index("-manifest-path") + 1])
        check(disk_manifest == [gce_disk_entry])

        for step_name in (
            "upload artifacts.verify blobs",
            "upload artifacts.upload",
            "upload artifacts.report provenance",
        ):
            cmd = steps[step_name].cmd
            flag = (
                "--manifest-path"
                if "report provenance" in step_name
                else "-manifest-path"
            )
            manifest = json.loads(cmd[cmd.index(flag) + 1])
            check(manifest == [gce_zbi_entry])

        check("create GCE image" in steps)
        check("upload artifacts.create GCE image" not in steps)

        step_names = list(steps)
        check(
            step_names.index("upload artifacts.upload priority artifacts")
            < step_names.index("upload artifacts.verify blobs")
        )
        check(
            step_names.index("upload artifacts.upload priority artifacts")
            < step_names.index("upload artifacts.upload")
        )
        check(
            step_names.index("upload artifacts.upload priority artifacts")
            < step_names.index("upload test orchestration inputs")
        )
        check(
            step_names.index("upload artifacts.upload priority artifacts")
            < step_names.index("create GCE image")
        )
        check(
            step_names.index("upload artifacts.report priority provenance")
            < step_names.index("snoop: report_stage (2)")
        )
        check(
            step_names.index("upload artifacts.report provenance")
            < step_names.index("snoop: report_stage (2)")
        )

    yield (
        test("test_on_gce_signing_and_provenance", tryjob=False)
        + properties(
            run_tests=True,
            gce_mediator=Fuchsia.Test.GCEMediator(
                endpoint="gcem-endpoint", cloud_project="gcem-cloud-project"
            ),
            test_on_gce=True,
            sign_artifacts=True,
            bcid_provenance=True,
        )
        + api.step_data(
            "upload artifacts.emit artifactory manifest",
            api.json.output([gce_disk_entry, gce_zbi_entry]),
        )
        + api.build.create_shards()
        + api.post_check(assert_gce_priority_upload_and_order)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("test_on_gce_disk_upload_failure", tryjob=False, status="FAILURE")
        + properties(
            run_tests=True,
            gce_mediator=Fuchsia.Test.GCEMediator(
                endpoint="gcem-endpoint", cloud_project="gcem-cloud-project"
            ),
            test_on_gce=True,
            bcid_provenance=True,
        )
        + api.step_data(
            "upload artifacts.emit artifactory manifest",
            api.json.output([gce_disk_entry, gce_zbi_entry]),
        )
        + api.step_data("upload artifacts.upload priority artifacts", retcode=1)
        + api.build.create_shards()
        + api.post_process(
            post_process.MustRun, "upload artifacts.upload priority artifacts"
        )
        + api.post_process(post_process.DoesNotRun, "upload artifacts.upload")
        + api.post_process(post_process.DoesNotRun, "create GCE image")
        + api.post_process(post_process.DoesNotRun, "snoop: report_stage (2)")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("test_on_gce_remaining_upload_failure", tryjob=False, status="FAILURE")
        + properties(
            run_tests=True,
            gce_mediator=Fuchsia.Test.GCEMediator(
                endpoint="gcem-endpoint", cloud_project="gcem-cloud-project"
            ),
            test_on_gce=True,
            bcid_provenance=True,
        )
        + api.step_data(
            "upload artifacts.emit artifactory manifest",
            api.json.output([gce_disk_entry, gce_zbi_entry]),
        )
        + api.step_data("upload artifacts.upload", retcode=1)
        + api.build.create_shards()
        + api.post_process(
            post_process.MustRun, "upload artifacts.upload priority artifacts"
        )
        + api.post_process(post_process.MustRun, "upload artifacts.upload")
        + api.post_process(post_process.DoesNotRun, "snoop: report_stage (2)")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test(
            "test_on_gce_post_signal_orchestration_failure",
            tryjob=False,
            status="INFRA_FAILURE",
        )
        + properties(
            run_tests=True,
            gce_mediator=Fuchsia.Test.GCEMediator(
                endpoint="gcem-endpoint", cloud_project="gcem-cloud-project"
            ),
            test_on_gce=True,
            bcid_provenance=True,
        )
        + api.step_data(
            "upload artifacts.emit artifactory manifest",
            api.json.output([gce_disk_entry, gce_zbi_entry]),
        )
        + api.step_data("upload test orchestration inputs.archive", retcode=1)
        + api.step_data("upload test orchestration inputs.archive (2)", retcode=1)
        + api.build.create_shards()
        + api.post_process(
            post_process.MustRun, "upload artifacts.upload priority artifacts"
        )
        + api.post_process(
            post_process.MustRun, "upload test orchestration inputs.archive"
        )
        + api.post_process(
            post_process.MustRun, "upload test orchestration inputs.archive (2)"
        )
        + api.post_process(post_process.DoesNotRun, "create GCE image")
        + api.post_process(post_process.DoesNotRun, "snoop: report_stage (2)")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("failed_build_cq", tryjob=True, status="FAILURE")
        + properties(
            run_tests=False,
            do_not_rebase_patch=True,
        )
        + api.properties(
            **{"$fuchsia/autocorrelator": {"ci_bucket": "ci", "ci_builder": "builder"}}
        )
        + api.step_data("build.ninja", retcode=1)
        + api.autocorrelator.check_try(
            [{"build_id": "456", "score": 0.98, "is_green": False}]
        )
        + api.autocorrelator.check_ci(
            {
                "build_id": "789",
                "score": 0.96,
                "is_green": False,
                "commit_dist": 0,
            }
        )
    )

    yield (
        test("failed_build_cq_no_rebase", tryjob=True, status="FAILURE")
        + properties(
            run_tests=False,
            do_not_rebase_patch=True,
        )
        + api.step_data("build.ninja", retcode=1)
        + api.step_data("read commit message.get change details", api.json.output({}))
    )

    yield (
        test("skip_if_no_tests_and_fail", tryjob=True, status="FAILURE")
        + properties()
        + api.step_data(
            "build.read testsharder params",
            api.raw_io.output_text('environment_tags: "value"'),
        )
    )

    yield (
        test("allow_no_tests", tryjob=True)
        + properties(allow_no_tests=True)
        + api.step_data(
            "build.read testsharder params",
            api.raw_io.output_text('environment_tags: "value"'),
        )
        + api.testsharder.execute("create test shards", shards=[])
    )

    yield (
        test("upstream_version_already_declared", tryjob=False)
        + properties(
            run_tests=False,
            is_release_version=True,
        )
        + api.release.ref_to_release_version(
            "releases/0.20191018.0.1", nesting="checkout.resolve release version"
        )
        + api.step_data(
            "publish assembly artifacts.register release version with update server",
            stderr=api.raw_io.output_text("Error: Upstream version already declared!"),
            retcode=1,
        )
    )

    yield (
        test(
            "build_only_true",
            tryjob=True,
            commit_msg="Foo\n\nBuild-Only: true",
            project="integration",
            git_repo=integration_remote,
        )
        + properties(run_tests=False)
        + api.build.fint_build_artifacts()
        + api.post_process(post_process.PropertyEquals, "build_only", True)
        + api.post_process(post_process.PropertyEquals, "run_all_tests", False)
    )

    yield (
        test(
            "no_test_exoneration_true",
            tryjob=True,
            commit_msg='Revert "Foo"\n\nNo-Test-Exoneration: true',
            project="integration",
            git_repo=integration_remote,
        )
        + properties(run_tests=False)
        + api.build.fint_build_artifacts()
        + api.post_process(post_process.PropertyEquals, "no_test_exoneration", True)
        + api.post_process(post_process.DropExpectation)
    )

    # Test the case where randomizing shard order gets enabled.
    yield (
        test("with_random_test_order_randomly_enabled", tryjob=True)
        + properties(run_tests=True)
        + api.build.create_shards()
        # This seed is chosen so that random_test_order_in_shards_seed
        # gets enabled (random() value < 0.001).
        + api.random.seed(1514)
        + api.post_process(
            post_process.PropertyEquals,
            RANDOM_TEST_ORDER_IN_SHARDS_SEED_PROPERTY,
            1167981504,
        )
        + api.post_process(
            post_process.PropertyEquals,
            RANDOM_TEST_ORDER_IN_SHARDS_FRACTION_PROPERTY,
            RANDOMIZE_TEST_ORDER_FRACTION,
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test the case where randomizing shard order gets disabled.
    yield (
        test("with_random_test_order_randomly_disabled", tryjob=True)
        + properties(run_tests=True)
        + api.build.create_shards()
        # This seed is chosen so that random_test_order_in_shards_seed
        # gets disabled (random() value > 0.999).
        + api.random.seed(2172)
        + api.post_process(
            post_process.PropertyEquals,
            RANDOM_TEST_ORDER_IN_SHARDS_SEED_PROPERTY,
            0,
        )
        + api.post_process(
            post_process.PropertyEquals,
            RANDOM_TEST_ORDER_IN_SHARDS_FRACTION_PROPERTY,
            RANDOMIZE_TEST_ORDER_FRACTION,
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test the case where randomizing shard partitioning gets enabled.
    yield (
        test("with_random_shard_partitioning_randomly_enabled", tryjob=True)
        # Set random_test_order_in_shards_seed explicitly so that RNG sampling
        # for test order randomization does not affect this test.
        + properties(
            run_tests=True,
            random_test_order_in_shards_seed=0,
        )
        + api.build.create_shards()
        # This seed is chosen so that random_shard_partitioning_seed
        # gets enabled (random() value < 0.01).
        + api.random.seed(1514)
        + api.post_process(
            post_process.PropertyEquals,
            RANDOM_SHARD_PARTITIONING_SEED_PROPERTY,
            1167981504,
        )
        + api.post_process(
            post_process.PropertyEquals,
            RANDOM_SHARD_PARTITIONING_FRACTION_PROPERTY,
            RANDOMIZE_SHARD_PARTITIONING_FRACTION,
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test that the seed input property gets used if provided.
    yield (
        api.buildbucket_util.test(
            "random_test_order_in_shards_seed_propagation",
        )
        + properties(
            run_tests=True,
            random_test_order_in_shards_seed=123000,
        )
        + api.build.create_shards()
        + api.post_process(
            post_process.PropertyEquals,
            RANDOM_TEST_ORDER_IN_SHARDS_SEED_PROPERTY,
            123000,
        )
        + api.post_process(
            post_process.PropertiesDoNotContain,
            RANDOM_TEST_ORDER_IN_SHARDS_FRACTION_PROPERTY,
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test that the seed input property gets used if provided.
    yield (
        api.buildbucket_util.test(
            "random_shard_partitioning_seed_propagation",
        )
        + properties(
            run_tests=True,
            random_shard_partitioning_seed=123000,
        )
        + api.build.create_shards()
        + api.post_process(
            post_process.PropertyEquals,
            RANDOM_SHARD_PARTITIONING_SEED_PROPERTY,
            123000,
        )
        + api.post_process(
            post_process.PropertiesDoNotContain,
            RANDOM_SHARD_PARTITIONING_FRACTION_PROPERTY,
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test that the testsharder_stats output property is reported from
    # testsharder's -stats-output-file output.
    yield (
        api.buildbucket_util.test(
            "testsharder_stats",
        )
        + properties(run_tests=True)
        + api.build.create_shards()
        + api.post_process(
            post_process.PropertyEquals,
            api.testsharder.TESTSHARDER_STATS_PROPERTY,
            {"longest_shard_duration_secs": 100},
        )
        + api.post_process(post_process.DropExpectation)
    )
