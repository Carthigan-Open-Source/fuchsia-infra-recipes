# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia and isolating build artifacts."""

from recipe_engine import post_process

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.infra.fuchsia import Fuchsia
from PB.recipes.fuchsia.fuchsia.build import InputProperties

PYTHON_VERSION_COMPATIBILITY = "PY3"

# These represent the location of the CAS digest in the output of this
# recipe when building SDK archives. Must be kept in sync with sdk.py.
SDK_ARCHIVE_STEP_NAME = "isolate artifacts"
SDK_ARCHIVE_OUTPUT_KEY = "isolated_output_hash"

DEPS = [
    "fuchsia/artifacts",
    "fuchsia/autocorrelator",
    "fuchsia/build",
    "fuchsia/buildbucket_util",
    "fuchsia/cas_util",
    "fuchsia/checkout",
    "fuchsia/cipd_util",
    "fuchsia/experimental",
    "fuchsia/fuchsia",
    "fuchsia/gce",
    "fuchsia/gerrit",
    "fuchsia/git",
    "fuchsia/sso",
    "fuchsia/swarming_retry",
    "fuchsia/testing_requests",
    "fuchsia/testsharder",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/python",
    "recipe_engine/raw_io",
    "recipe_engine/step",
    "recipe_engine/swarming",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    if props.parent_id:
        # Present a link to make it easier to navigate to the parent's build
        # results page.
        with api.step.nest("parent build") as presentation:
            presentation.links[props.parent_id] = parent_build_url(api, props.parent_id)

    spec = props.spec
    api.fuchsia.setup(spec)

    bb_input = api.buildbucket.build.input

    if spec.build.run_tests and not props.parent_id:
        raise api.python.infra_failing_step(
            "no parent_id", "subbuilds can only be triggered by parent builds"
        )

    checkout = api.checkout.from_spec(
        spec.checkout, use_incremental_cache=spec.build.incremental
    )

    with api.step.nest("got_revision") as presentation:
        # Set got_revision to the baseline integration revision for the binary-size
        # Gerrit plugin.
        # TODO(olivernewman): Move this into the checkout recipe module, as it's
        # not specific to this recipe.
        presentation.properties[
            api.checkout.GOT_REVISION_PROPERTY
        ] = checkout.integration_revision

    # Load test multipliers before building so we can fail fast if the message is
    # malformed, which avoids wasting a build.
    multipliers = []
    if bb_input.gerrit_changes and not props.collect_coverage:
        with api.step.nest("test multipliers") as presentation:
            multipliers = read_multipliers(api, bb_input, checkout)
            presentation.logs["multipliers"] = api.json.dumps(
                [m.render_to_jsonish() for m in multipliers], indent=2
            )

    # Give SDK subbuilds their own namespaces for upload, so they do not clobber
    # in the case of multiple subbuilds.
    if not props.parent_id or spec.build.sdk_subbuild:
        upload_namespace = api.buildbucket_util.id
    else:
        upload_namespace = props.parent_id

    if spec.artifact_gcs_bucket:
        checkout.upload_results(spec.artifact_gcs_bucket, namespace=upload_namespace)

    repo_path = None
    if props.perfcompare:
        # Do input checks to catch problems before doing the build.
        assert (
            bb_input.gerrit_changes
        ), "perfcompare mode is for CQ builds only, not CI: no Gerrit changes found"
        project = bb_input.gerrit_changes[0].project
        with api.context(cwd=checkout.root_dir):
            repo_path = checkout.project(project)["path"]

    # In perfcompare mode, we want each test to run a predictable number
    # of times, regardless of the files being changed.
    # In coverage mode, we want to collect all possible coverage from all tests
    # so we don't want to abort early if an affected test task fails.
    use_affected_tests = not props.perfcompare and (
        props.affected_tests_only or not props.collect_coverage
    )

    try:
        run_build_steps(
            api,
            spec,
            props.parent_id,
            upload_namespace,
            checkout,
            bb_input,
            multipliers,
            without_cl=False,
            comment_led=props.comment_led,
            use_affected_tests=use_affected_tests,
            affected_tests_only=props.affected_tests_only,
            collect_coverage=props.collect_coverage,
        )
    except api.step.StepFailure as exc:
        if api.buildbucket_util.is_tryjob:
            with api.step.nest("check for correlated failures") as parent_step:
                api.autocorrelator.check_try(
                    "check try",
                    exc,
                    exc.reason,
                    ignore_skipped_build=True,
                )
                api.autocorrelator.check_ci(
                    "check ci",
                    checkout.integration_revision,
                    exc,
                    exc.reason,
                )
                api.autocorrelator.set_properties(parent_step)
        raise api.autocorrelator.compose_exception(exc)

    if props.perfcompare:
        with api.step.nest("build without CL"):
            # Unapply the topmost Git commit that was applied from Gerrit.  If
            # the CQ is testing a stack of multiple CLs from Gerrit, the other
            # CLs are left applied.
            # TODO(mseaborn): This does not handle cases where the CL changed
            # Jiri manifest files or contained a patches.json file.
            api.git.raw_checkout(
                step_name='git checkout of "without CL" revision',
                ref="HEAD^",
                directory=repo_path,
            )
            run_build_steps(
                api,
                spec,
                props.parent_id,
                upload_namespace,
                checkout,
                bb_input,
                multipliers,
                without_cl=True,
                comment_led=props.comment_led,
                use_affected_tests=use_affected_tests,
                affected_tests_only=props.affected_tests_only,
                collect_coverage=props.collect_coverage,
            )


def run_build_steps(
    api,
    spec,
    parent_id,
    upload_namespace,
    checkout,
    bb_input,
    modifiers,
    without_cl,
    comment_led,
    use_affected_tests,
    affected_tests_only,
    collect_coverage,
):
    if spec.build.upload_results:
        assert spec.gcs_bucket, "gcs_bucket must be set if build.upload_results is"

    if without_cl:
        upload_namespace += "_without_cl"

    # If SDK subbuild, set SDK ID to parent ID.
    sdk_id = parent_id if spec.build.sdk_subbuild else None
    build_results = api.build.with_options(
        checkout,
        spec.build.fint_params_path,
        allow_dirty=without_cl,
        collect_coverage=collect_coverage,
        gcs_bucket=spec.gcs_bucket,
        incremental=spec.build.incremental,
        sdk_id=sdk_id,
        stats_gcs_bucket=spec.build.stats_gcs_bucket,
        timeout_secs=spec.build.timeout_secs or 90 * 60,
        upload_namespace=upload_namespace,
    )

    postprocess_build(
        api,
        spec,
        parent_id,
        upload_namespace,
        checkout,
        bb_input,
        modifiers,
        without_cl,
        comment_led,
        use_affected_tests,
        affected_tests_only,
        build_results,
    )


def postprocess_build(
    api,
    spec,
    parent_id,
    upload_namespace,
    checkout,
    bb_input,
    modifiers,
    without_cl,
    comment_led,
    use_affected_tests,
    affected_tests_only,
    build_results,
):
    had_input_multipliers = bool(modifiers)

    with api.step.nest("check if build skipped") as presentation:
        presentation.properties["skipped_because_unaffected"] = not build_results
        if not build_results:
            return

    # For simplicity we pass them into testsharder.execute() even if use_affected_tests
    # is False; initialize them here so we can do that.
    affected_tests = []
    affected_tests_max_attempts = 0

    if spec.build.run_tests and not without_cl:
        affected_tests = build_results.affected_tests
        with api.step.nest("record affected_tests_no_work") as presentation:
            presentation.properties["affected_tests_no_work"] = build_results.no_work
        if build_results.no_work:
            build_results.upload_tracing_data(
                gcs_bucket=spec.artifact_gcs_bucket,
                namespace=upload_namespace,
            )
            if spec.build.upload_results:
                assert spec.gcs_bucket
                build_results.upload(
                    gcs_bucket=spec.gcs_bucket,
                    is_release_version=spec.checkout.is_release_version,
                    namespace=upload_namespace,
                )
            return
        max_attempts_per_test = 1
        if not spec.test.retry_task_on_test_failure:
            max_attempts_per_test = (
                spec.test.max_attempts or api.swarming_retry.DEFAULT_MAX_ATTEMPTS
            )
        affected_tests_max_attempts = max_attempts_per_test
        # Add modifiers to specify that these tests are affected.
        if (
            not spec.test.affected_tests_multiply_threshold
            and use_affected_tests
            and affected_tests
        ):
            modifiers.extend(
                api.testsharder.affected_test_modifiers(
                    affected_tests, affected_tests_max_attempts
                )
            )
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

    build_results.upload_tracing_data(
        gcs_bucket=spec.artifact_gcs_bucket,
        namespace=upload_namespace,
    )
    if spec.build.upload_results:
        assert spec.gcs_bucket
        build_results.upload(
            gcs_bucket=spec.gcs_bucket,
            is_release_version=spec.checkout.is_release_version,
            namespace=upload_namespace,
        )

    if spec.build.assembly_artifacts_cipd_package:
        try:
            with api.step.nest("publish assembly artifacts to cipd"):
                tree = api.file.symlink_tree(api.path.mkdtemp("assembly-artifacts"))
                for dest, source in build_results.cipd_assembly_artifacts.items():
                    tree.register_link(source, tree.root.join(dest))
                tree.create_links("create links")
                api.cipd_util.upload_package(
                    pkg_name=spec.build.assembly_artifacts_cipd_package,
                    pkg_root=tree.root,
                    pkg_paths=[tree.root],
                    search_tag={"git_revision": checkout.integration_revision},
                )
        except Exception:  # pragma: no cover
            # TODO(fxbug.dev/87010): Don't silence failures once this logic is
            # confirmed to work.
            pass

    binary_sizes = build_results.check_binary_sizes()
    if spec.build.run_codesize:
        build_results.generate_codesize_report()

    # In SDK subbuild mode, upload SDK archive and ninja targets to CAS.
    if spec.build.sdk_subbuild:
        sdk_archive_path = build_results.build_dir.join("sdk", "archive")
        upload_paths = []
        # TODO(olivernewman): Move this target filtering logic into `fint build`.
        sdk_ninja_targets = [
            target
            for target in build_results.fint_build_artifacts.built_targets
            if target.startswith("sdk/archive")
        ]
        for ninja_target in sdk_ninja_targets:
            upload_paths.append(build_results.build_dir.join(*ninja_target.split("/")))
        sdk_archive_digest = api.cas_util.upload(
            sdk_archive_path, upload_paths, step_name=SDK_ARCHIVE_STEP_NAME
        )
        api.step.active_result.presentation.properties[
            SDK_ARCHIVE_OUTPUT_KEY
        ] = sdk_archive_digest

    # Must be set before testing_requests.task_requests() is called.
    api.artifacts.gcs_bucket = spec.artifact_gcs_bucket
    api.artifacts.namespace = upload_namespace

    # If the user didn't specifically request multipliers, testsharder
    # may still have produced them. In that case don't report anything.
    should_report_multipliers = had_input_multipliers
    if spec.build.run_tests:
        if parent_id.isdigit():
            # Use parent build so that testing task requests refer to
            # that build, which actually orchestrates testing.
            buildbucket_build = api.buildbucket.get(int(parent_id))
            # If it's a try build, the parent build will not have its gitiles_commit
            # populated (it's populated at runtime by `build_input_resolver`, but
            # that doesn't change the input values stored in Buildbucket). So we need
            # to populate it with the same commit that `build_input_resolver`
            # resolved for the subbuild.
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
            if not comment_led:
                should_report_multipliers = False

        build_url = parent_build_url(api, parent_id)

        shards = api.testsharder.execute(
            "create test shards",
            testsharder_path=build_results.tool("testsharder"),
            build_dir=build_results.build_dir,
            max_shard_size=spec.test.max_shard_size,
            target_duration_secs=spec.test.target_shard_duration_secs,
            per_test_timeout_secs=spec.test.per_test_timeout_secs,
            max_shards_per_env=spec.test.max_shards_per_env,
            modifiers=modifiers,
            tags=spec.build.environment_tags,
            # TODO(fxbug.dev/50301): Remove "and" once rolled out.
            use_affected_tests=use_affected_tests
            and spec.test.affected_tests_multiply_threshold,
            affected_tests=affected_tests,
            affected_tests_multiply_threshold=spec.test.affected_tests_multiply_threshold,
            affected_tests_max_attempts=affected_tests_max_attempts,
            affected_only=affected_tests_only and affected_tests,
            hermetic_deps=spec.test.use_cas,
            pave=spec.test.pave,
            disabled_device_types=spec.test.disabled_device_types,
        )

        if bb_input.gerrit_changes and should_report_multipliers:
            gerrit_change = bb_input.gerrit_changes[0]
            report_multipliers(api, shards, gerrit_change, build_url)

        task_requests = api.testing_requests.task_requests(
            build_results,
            buildbucket_build,
            spec.test.pool,
            shards,
            spec.test.swarming_expiration_timeout_secs,
            spec.test.swarming_io_timeout_secs,
            spec.test.use_runtests,
            spec.test.timeout_secs,
            default_service_account=spec.test.default_service_account,
            pave=spec.test.pave,
            targets_serial=spec.test.targets_serial,
            catapult_dashboard_master=spec.test.catapult_dashboard_master,
            catapult_dashboard_bot=spec.test.catapult_dashboard_bot,
            release_branch=checkout.release_branch,
            release_version=checkout.release_version,
            zircon_args=spec.test.zircon_args,
            gcem_host=spec.test.gce_mediator.endpoint,
            gcem_cloud_project=spec.test.gce_mediator.cloud_project,
            gcem_machine_shape=spec.test.gce_mediator.machine_shape,
            use_ffx=spec.test.use_ffx,
            use_cas=spec.test.use_cas,
        )

        orchestration_inputs = api.build.test_orchestration_inputs_from_build_results(
            build_results,
            task_requests,
            include_generated_sources=any(
                v in build_results.set_metadata.variants
                for v in ["coverage", "coverage-rust", "coverage-cts", "profile"]
            ),
        )
        orchestration_inputs_digest = orchestration_inputs.upload()
        step_result = api.step("logging orchestration_inputs_hash", cmd=None)
        dest_property = api.build.test_orchestration_inputs_property_name(without_cl)
        step_result.presentation.properties[dest_property] = orchestration_inputs_digest

    if spec.artifact_gcs_bucket:
        api.artifacts.upload(
            "upload artifacts",
            build_results,
            upload_host_tests=spec.build.run_tests,
            sign_artifacts=spec.build.sign_artifacts,
        )
        if (
            api.experimental.test_on_gce
            and spec.build.run_tests
            and build_results.set_metadata.target_arch == "x64"
        ):
            api.gce.create_image(
                spec.test.gce_mediator.endpoint,
                spec.test.gce_mediator.cloud_project,
                build_results.images,
                api.buildbucket.build.infra.swarming.parent_run_id,
                spec.artifact_gcs_bucket,
                upload_namespace,
            )

    if spec.build.size_diff_ci_bucket and binary_sizes:
        # Run this step as late as possible to increase the odds that a baseline
        # CI build is found.
        diff = build_results.compute_size_diff(
            api.sso.sso_to_https(spec.checkout.remote),
            checkout.integration_revision,
            spec.build.size_diff_ci_bucket,
            binary_sizes,
            ci_builder=spec.build.size_diff_ci_builder,
        )
        # It's possible that the build was scheduled manually without a CL
        # input, so we shouldn't attempt to report size creep in this case. Also
        # skip if the diff was not computed.
        if bb_input.gerrit_changes and diff and diff["creep_budget_exceeded"]:
            report_size_creep(
                api,
                bb_input.gerrit_changes[0],
                size_creep_label=spec.build.size_creep_label,
            )


def report_size_creep(api, gerrit_change, size_creep_label=None):
    exempt = True

    # Include a link to the build for posterity, but recommend the binary size
    # table in Gerrit for the preferred UI.
    message = (
        "One or more binary size creep budget(s) were exceeded in build %s. "
        "See the binary size table in Gerrit for more details."
        % api.buildbucket_util.build_url
    )

    if size_creep_label:
        change_details = api.gerrit.change_details(
            name="get change details",
            change_id=str(gerrit_change.change),
        ).json.output
        if change_details.get("labels", {}).get(size_creep_label, {}).get("approved"):
            message += (
                "\n\nNote: size creep checks are bypassed on this change due "
                "to %s+1 exemption."
            )
        else:
            # TODO(fxbug.dev/85953): Add size rotation link for reviewer.
            message += (
                "\n\nIf this change cannot be reworked to fit under the creep "
                "budgets, request a %s+1 exemption and then retry the build."
                % size_creep_label
            )
            exempt = False

    set_gerrit_comment(
        api,
        "report size creep",
        gerrit_change,
        message,
    )

    if not exempt:
        raise api.step.StepFailure("binary size creep budget(s) exceeded")


def parent_build_url(api, parent_id):
    if parent_id.isdigit():
        return "https://ci.chromium.org/b/%s" % parent_id
    return "https://ci.chromium.org/swarming/task/%s?server=%s" % (
        api.swarming.task_id,
        api.buildbucket.build.infra.swarming.hostname,
    )


def read_multipliers(api, bb_input, checkout):
    # Get project dir for gerrit change from source info
    gerrit_change = bb_input.gerrit_changes[0]
    change_remote = "https://%s/%s" % (
        gerrit_change.host.replace("-review", ""),
        gerrit_change.project,
    )

    project_dir = None
    for repo in checkout.source_info:
        relpath = repo["relativePath"]
        if api.sso.sso_to_https(repo["remote"]) == change_remote:
            if relpath == ".":
                project_dir = checkout.root_dir
            else:
                project_dir = checkout.root_dir.join(relpath)
            break

    if not project_dir:
        return []

    with api.context(cwd=project_dir):
        commit_msg = api.git.get_commit_message(step_name="get commit msg")
    return api.testsharder.extract_multipliers(commit_msg)


def report_multipliers(api, shards, gerrit_change, build_url):
    has_multiplier_shards = False
    for shard in shards:
        # A multiplier shard will start with "multiplied:".
        # TODO(fxb/51896): Remove dependency on shard name.
        if shard.name.startswith("multiplied:"):
            has_multiplier_shards = True
            break
    if has_multiplier_shards:
        set_gerrit_comment(
            api,
            "report multiplier shards",
            gerrit_change,
            (
                "A builder created multiplier shards. Click the following "
                "link for more details: %s" % build_url
            ),
        )


def set_gerrit_comment(api, step_name, gerrit_change, message):
    try:
        api.gerrit.set_review(
            step_name,
            str(gerrit_change.change),
            message=message,
            test_data=api.json.test_api.output({}),
        )
    except api.step.StepFailure:
        # Comment failures shouldn't fail the build.
        pass


def GenTests(api):
    def properties(
        sdk_subbuild=False,
        run_tests=True,
        gcs_bucket=None,
        pave=True,
        catapult_dashboard_master=None,
        catapult_dashboard_bot=None,
        max_attempts_per_test=0,
        retry_task_on_test_failure=False,
        gce_mediator=None,
        size_diff_ci_bucket=None,
        size_creep_label=None,
        run_codesize=False,
        build_timeout_secs=0,
        # We rely on the buildbucket test API using this same
        # ID for ci_build_message and the builds returned by get().
        parent_id=str(api.buildbucket.ci_build_message().id),
        assembly_artifacts_cipd_package="",
        **kwargs
    ):
        test_spec = None
        if run_tests:
            test_spec = Fuchsia.Test(
                max_shard_size=0,
                target_shard_duration_secs=10 * 60,
                per_test_timeout_secs=5 * 60,
                max_shards_per_env=8,
                timeout_secs=30 * 60,
                pool="fuchsia.tests",
                swarming_expiration_timeout_secs=10 * 60,
                swarming_io_timeout_secs=5 * 60,
                default_service_account="service_account",
                targets_serial=True,
                pave=pave,
                catapult_dashboard_master=catapult_dashboard_master,
                catapult_dashboard_bot=catapult_dashboard_bot,
                max_attempts_per_test=max_attempts_per_test,
                retry_task_on_test_failure=retry_task_on_test_failure,
                gce_mediator=gce_mediator,
            )
        return api.properties(
            parent_id=parent_id,
            spec=Fuchsia(
                checkout=Fuchsia.Checkout(
                    manifest="minimal",
                    project="integration",
                    remote="https://fuchsia.googlesource.com/manifest",
                ),
                build=Fuchsia.Build(
                    run_tests=run_tests,
                    sdk_subbuild=sdk_subbuild,
                    upload_results=bool(gcs_bucket),
                    stats_gcs_bucket=gcs_bucket,
                    timeout_secs=build_timeout_secs,
                    fint_params_path="fint_params/core.textproto",
                    run_codesize=run_codesize,
                    size_diff_ci_bucket=size_diff_ci_bucket,
                    size_creep_label=size_creep_label,
                    assembly_artifacts_cipd_package=assembly_artifacts_cipd_package,
                ),
                test=test_spec,
                gcs_bucket=gcs_bucket,
                artifact_gcs_bucket="fuchsia-infra-artifacts",
            ),
            **kwargs
        )

    integration_remote = "https://fuchsia.googlesource.com/integration"

    def test(name, status="success", tryjob=True, source_info=True, **kwargs):
        ret = api.buildbucket_util.test(name, tryjob=tryjob, status=status, **kwargs)
        if source_info:
            ret += api.checkout.source_info(
                [
                    {
                        "name": "integration",
                        "remote": integration_remote,
                        "revision": "a491082dc1b632bbcd60ba3618d20b503c2de738",
                        "relativePath": "integration",
                    },
                    {
                        "name": "fuchsia",
                        "remote": "https://fuchsia.googlesource.com/fuchsia",
                        "revision": "a491082dc1b632bbcd60ba3618d20b503c2de738",
                        "relativePath": ".",
                    },
                ]
            )
        return ret

    yield (
        test("default", tryjob=False)
        + properties(
            gcs_bucket="fuchsia-infra",
            run_tests=True,
            assembly_artifacts_cipd_package="fuchsia/assembly-inputs/core.x64",
        )
        + api.build.fint_set_artifacts(metadata=dict(variants=["profile"]))
        + api.build.create_shards()
    )

    yield (
        test("non_numeric_parent_id", tryjob=False)
        + properties(
            parent_id="not-a-number", gcs_bucket="fuchsia-infra", run_tests=True
        )
        + api.build.create_shards()
    )

    yield (
        test("subbuild_no_parent_id", status="infra_failure", source_info=False)
        + properties(run_tests=True, parent_id="")
    )

    # Test the case where the test spec includes fields that enable uploading
    # to the Catapult performance dashboard.
    yield (
        test("catapult_dashboard_upload_enabled", tryjob=False)
        + properties(
            gcs_bucket="fuchsia-infra",
            run_tests=True,
            catapult_dashboard_master="example.fuchsia.global.ci",
            catapult_dashboard_bot="example-core.x64-nuc",
        )
        + api.build.create_shards()
    )

    yield (
        test("default_cq", tryjob=True)
        + properties(
            gcs_bucket="fuchsia-infra",
            size_diff_ci_bucket="ci",
            size_creep_label="Size-Review",
            run_codesize=True,
            run_tests=True,
            max_attempts_per_test=5,
            build_timeout_secs=120 * 60,
        )
        + api.build.create_shards()
        + api.step_data(
            "compute size diff.diff ci",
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
            "get change details",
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
        test("size_review_not_set", tryjob=True, status="failure")
        + properties(
            gcs_bucket="fuchsia-infra",
            size_diff_ci_bucket="ci",
            size_creep_label="Size-Review",
            run_codesize=True,
            run_tests=True,
            max_attempts_per_test=5,
            build_timeout_secs=120 * 60,
        )
        + api.build.create_shards()
        + api.step_data(
            "compute size diff.diff ci",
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
            "get change details",
            api.json.output({"labels": {}}),
        )
    )

    # Test that max_attempts_per_test is ignored if no affected tests are
    # detected and default within-task attempts will be set to 1 if
    # retry_task_on_test_failure is set to True.
    yield (
        test("default_cq_no_affected_retry_task_on_test_failure", tryjob=True)
        + properties(
            gcs_bucket="fuchsia-infra",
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
        + properties(gcs_bucket="fuchsia-infra")
        + api.build.fint_set_artifacts(skip_build=True)
    )

    yield (
        test("affected_tests_no_work", tryjob=True)
        + properties(gcs_bucket="fuchsia-infra")
        + api.build.fint_build_artifacts(build_not_affected=True)
    )

    yield (
        test(
            "default_multipliers",
            tryjob=True,
            # Values chosen to match source_info so that we trigger the test
            # multipliers code path.
            project="integration",
            git_repo=integration_remote,
        )
        + properties(run_tests=True)
        + api.build.create_shards(with_multipliers=True)
        + api.step_data(
            "test multipliers.get commit msg",
            api.raw_io.stream_output_text("Foo\n\nMultiply: foo_tests: 123"),
        )
        + api.step_data("report multiplier shards", retcode=1)
        + api.post_process(post_process.MustRun, "isolate test orchestration inputs")
    )

    yield (
        test("sdk", tryjob=False)
        + properties(run_tests=False, sdk_subbuild=True, parent_id="sdk-id")
        + api.build.fint_build_artifacts(
            built_targets=[
                "sdk/archive/core.tar.gz",
                "sdk/archive/fuchsia_dart.tar.gz",
            ],
        )
    )

    cq_perfcompare_test = (
        test(
            "cq_perfcompare",
            tryjob=True,
            repo="third_party/example_repo",
        )
        + properties(
            gcs_bucket="fuchsia-infra",
            run_tests=True,
            max_attempts_per_test=5,
            perfcompare=True,
        )
        + api.build.create_shards()
    )
    cq_perfcompare_test.step_data[
        "build without CL.create test shards"
    ] = cq_perfcompare_test.step_data["create test shards"]
    yield cq_perfcompare_test

    yield (
        test("test_on_gce", tryjob=False)
        + properties(
            gcs_bucket="fuchsia-infra",
            run_tests=True,
            gce_mediator=Fuchsia.Test.GCEMediator(
                endpoint="gcem-endpoint", cloud_project="gcem-cloud-project"
            ),
            **{"experimental.test_on_gce": True}
        )
        + api.buildbucket.build(
            build_pb2.Build(
                infra=build_pb2.BuildInfra(
                    swarming=build_pb2.BuildInfra.Swarming(
                        hostname="chrome-swarming.appspot.com",
                        parent_run_id=" 50a11839dfdb5911",
                    )
                )
            )
        )
        + api.build.create_shards()
    )

    yield (
        test("failed_build_cq", tryjob=True, status="failure")
        + properties(
            gcs_bucket="fuchsia-infra",
            run_tests=False,
            **{"$fuchsia/autocorrelator": {"ci_bucket": "ci", "ci_builder": "builder"}}
        )
        + api.step_data("build.ninja", retcode=1)
        + api.autocorrelator.check_try(
            "check for correlated failures.check try",
            test_data=[{"build_id": "456", "score": 0.98, "is_green": False}],
        )
        + api.autocorrelator.check_ci(
            "check for correlated failures.check ci",
            test_data={
                "build_id": "789",
                "score": 0.96,
                "is_green": False,
                "commit_dist": 0,
            },
        )
    )
