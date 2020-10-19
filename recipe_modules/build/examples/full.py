# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia."""

from recipe_engine.config import Enum, List
from recipe_engine.recipe_api import Property

from PB.infra.fuchsia import Fuchsia

TARGETS = ["arm64", "x64"]

BUILD_TYPES = ["debug", "release", "thinlto", "lto"]

DEPS = [
    "fuchsia/artifacts",
    "fuchsia/build",
    "fuchsia/checkout",
    "fuchsia/jiri",
    "fuchsia/recipe_testing",
    "fuchsia/testing_requests",
    "fuchsia/testsharder",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = {
    # Properties controlling a Fuchsia build.
    "target": Property(kind=Enum(*TARGETS), help="Target to build"),
    "build_type": Property(
        kind=Enum(*BUILD_TYPES), help="The build type", default="debug"
    ),
    "packages": Property(kind=List(basestring), help="Packages to build", default=[]),
    "cache_packages": Property(
        kind=List(basestring),
        help="Packages to build and add to the cache set",
        default=[],
    ),
    "universe_packages": Property(
        kind=List(basestring),
        help="Packages to build and add to the universe set",
        default=[],
    ),
    "variants": Property(
        kind=List(basestring), help="--variant arguments to gen.py", default=[]
    ),
    "gn_args": Property(
        kind=List(basestring), help="Extra args to pass to GN", default=[]
    ),
    "ninja_targets": Property(
        kind=List(basestring), help="Extra target args to pass to ninja", default=[]
    ),
    "board": Property(kind=str, help="Board to build", default=None),
    "product": Property(kind=str, help="Product to build", default=None),
    "build_images": Property(
        kind=bool,
        help="Whether to build images needed to boot and test fuchsia.",
        default=False,
    ),
    "gcs_bucket": Property(
        kind=str,
        help="GCS bucket for uploading checkout, build, and test results",
        default="",
    ),
    "export_compdb": Property(
        kind=bool, help="Whether to export a compdb from GN.", default=False
    ),
    "release_version": Property(
        kind=str, help="The release version of the checkout.", default=None
    ),
    "extract_artifacts": Property(
        kind=bool, help="Whether to extract the test input artifacts", default=False
    ),
    "exclude_images": Property(
        param_name="exclude_images",
        kind=bool,
        help="Whether to exclude the building of images",
        default=False,
    ),
    "sdk_id": Property(kind=str, help="sdk_id to set in GN", default="sdk-id"),
    "include_archives": Property(
        kind=bool, help="Whether to include archives in the build", default=True
    ),
    "pave": Property(
        kind=bool,
        help="Whether images will be paved to the target device",
        default=True,
    ),
    "skip_if_unaffected": Property(
        kind=bool,
        help="Whether to skip the build if modified files don't affect it",
        default=False,
    ),
    "use_goma": Property(kind=bool, help="Whether to use goma to build", default=True),
    "use_fint": Property(kind=bool, help="Whether to use fint to build", default=False),
}


def RunSteps(
    api,
    target,
    build_type,
    packages,
    cache_packages,
    universe_packages,
    variants,
    gn_args,
    ninja_targets,
    board,
    product,
    gcs_bucket,
    release_version,
    extract_artifacts,
    exclude_images,
    sdk_id,
    include_archives,
    pave,
    skip_if_unaffected,
    use_goma,
    use_fint,
):
    checkout_root = api.path["start_dir"]
    checkout = api.checkout.CheckoutResults(
        root_dir=checkout_root,
        snapshot_file=checkout_root.join("snapshot"),
        release_version=release_version,
        source_info={},
    )

    build_spec = Fuchsia.Build(
        target=target,
        build_type=build_type,
        packages=packages,
        cache_packages=cache_packages,
        universe_packages=universe_packages,
        variants=variants,
        gn_args=gn_args,
        ninja_targets=ninja_targets,
        board=board,
        # Trigger building of host tests for coverage.
        # This is also a realistic combination of settings:
        # we frequently exclude images when we're not running tests.
        run_tests=not exclude_images,
        product=product,
        include_archives=include_archives,
        exclude_images=exclude_images,
        skip_if_unaffected=skip_if_unaffected,
        test_durations_file="prebuilt/infra/test_durations/fuchsia/build_config.json",
        default_test_durations_file="prebuilt/infra/test_duration/fuchsia/default.json",
        upload_results=bool(gcs_bucket),
        use_goma=use_goma,
        fint_set=use_fint,
        static_spec_path="infra/specs/static-spec.textproto",
    )
    build = api.build.from_spec(
        build_spec, checkout, pave=pave, sdk_id=sdk_id, gcs_bucket=gcs_bucket,
    )
    if not build:
        assert skip_if_unaffected and not api.recipe_testing.enabled
        return

    # One may more precisely parametrize a build by using the gen() and ninja()
    # methods.
    gn_results = api.build.gen(
        checkout=checkout,
        fuchsia_build_dir=api.path["start_dir"].join("another", "out"),
        target=target,
        build_type=build_type,
        board=board,
        product=product,
        packages=packages,
        cache_packages=cache_packages,
        universe_packages=universe_packages,
        variants=variants,
        args=gn_args,
        export_compdb=True,
        export_project=True,
        use_goma=use_goma,
    )

    gn_results.filtered_compdb(["third_party"])
    gn_results.zbi_tests  # pylint: disable=pointless-statement

    build.calculate_affected_tests(api.buildbucket.build.input)

    api.build.ninja(
        gn_results=gn_results,
        build_generated_sources=True,
        build_zbi_tests=True,
        use_goma=use_goma,
    )

    # These statements are just for test coverage, so don't lint them.
    # pylint: disable=pointless-statement
    build.variants
    build.build_type
    build.secret_specs
    build.generated_sources
    try:
        build.tool("does-not-exist")
    except api.build.NoSuchTool:
        pass
    # pylint: enable=pointless-statement

    # This might raise a step failure if the size > limit.
    try:
        build.check_filesystem_sizes()
    except api.step.StepFailure:
        pass

    if gcs_bucket:
        build.upload_results(
            gcs_bucket=gcs_bucket, is_release_version=bool(release_version),
        )
        build.upload_stats(gcs_bucket, "namespace")

    # Run the testsharder to collect test specifications and shard them.
    # Always create shards regardless test_in_shards in true or not.
    shards = api.testsharder.execute(
        "create test shards",
        testsharder_path=build.tool("testsharder"),
        build_dir=build.fuchsia_build_dir,
        tags=[],
    )

    if extract_artifacts:
        # Extract and manipulate a TestOrchestrationInputs object for test coverage.
        # artifacts has to be configured before calling task_requests().
        api.artifacts.gcs_bucket = gcs_bucket
        api.artifacts.uuid = "uuid"
        task_requests = api.testing_requests.task_requests(
            build,
            api.buildbucket.build,
            0,
            "DUMMY.POOL",
            shards,
            0,
            0,
            True,
            timeout_secs=0,
        )
        test_orchestration_inputs = api.build.test_orchestration_inputs_from_build_results(
            build, task_requests, include_generated_sources=True
        )
        test_orchestration_inputs.isolate()
        api.build.download_test_orchestration_inputs("")
        api.build.test_orchestration_inputs_property_name(False)
        api.build.test_orchestration_inputs_property_name(True)


def GenTests(api):
    # Test cases that run no tests.
    yield api.build.test("default")

    yield api.build.test(
        "default_cq",
        properties={"include_archives": False, "gcs_bucket": "fuchsia-build"},
        tryjob=True,
        with_multipliers=True,
        affected_tests_no_work=False,
    )

    yield api.build.test(
        "skip_affected_tests_on_integration_repo",
        tryjob=True,
        git_repo="https://fuchsia.googlesource.com/integration",
    )

    yield api.build.test(
        "skip_if_unaffected",
        properties={"skip_if_unaffected": True},
        tryjob=True,
        create_shards=False,
    )

    yield api.build.test(
        "no_skip_if_recipe_testing_enabled",
        properties={
            "skip_if_unaffected": True,
            "$fuchsia/recipe_testing": {"enabled": True},
        },
        tryjob=True,
    )

    yield (
        api.build.test(
            "skip_if_unaffected_mixed",
            properties={"skip_if_unaffected": True},
            tryjob=True,
        )
        + api.step_data(
            "build.check should build.zircon",
            stdout=api.json.output({"result": "Build"}),
            override=True,
        )
        + api.step_data(
            "build.check should build.fuchsia",
            stdout=api.json.output({"result": "NoBuild"}),
            override=True,
        )
    )

    yield api.build.test("netboot", properties={"pave": False})

    yield (
        # A subbuild should use the duration file corresponding to its parent
        # builder.
        api.build.test("subbuild")
        + api.buildbucket.ci_build(
            project="fuchsia",
            git_repo="https://fuchsia.googlesource.com/fuchsia",
            builder="builder-subbuild",
        )
    )

    # Various property edge cases.
    yield api.build.test("mac", properties={}) + api.platform.name("mac")
    yield api.build.test(
        "goma_local_cache", properties={"goma_local_cache": True},
    )

    yield api.build.test(
        "release_with_version",
        properties={
            "build_type": "release",
            "release_version": "0.19700101.0.77",
            "product": "topaz/products/default.gni",
            "board": "topaz/boards/x64.gni",
            "export_compdb": True,
            "build_generated_sources": True,
        },
    )

    # Test signing a release build.
    yield api.build.test(
        "release_with_signature",
        properties={
            "build_type": "release",
            "release_version": "0.19700101.0.77",
            "product": "topaz/products/default.gni",
            "board": "topaz/boards/x64.gni",
        },
    ) + api.step_data(
        "upload build results.run signing script",
        stdout=api.raw_io.output("signature"),
    )

    yield api.build.test(
        "fint",
        properties={
            "use_fint": True,
            "build.rust_toolchain": {
                "type": "cipd",
                "instance": api.cipd.make_resolved_version(None),
            },
            "use_goma": False,
            "release_version": "0.19700101.0.77",
        },
    )

    download_orchestration_inputs = api.testing_requests.task_requests_step_data(
        [api.testing_requests.task_request_jsonish(legacy_qemu=True)],
        "download test orchestration inputs.load task requests",
    ) + api.step_data(
        "download test orchestration inputs.load triage sources",
        api.json.output(["config.triage", "other/config.triage"]),
    )
    yield api.build.test(
        "thinlto__gn_args__extract_artifacts",
        properties={
            "variants": ["thinlto"],
            "gn_args": ["super_arg=false", "less_super_arg=true"],
            "extract_artifacts": True,
        },
    ) + download_orchestration_inputs

    yield api.build.test(
        "asan__ninja_targets",
        target="arm64",
        variants=["host_asan", "asan"],
        properties={
            "build_images": True,
            "gcs_bucket": "###fuchsia-build###",
            "ninja_targets": ["//target:one", "//target:two"],
        },
    )

    yield api.build.test(
        "exclude_images__with_packages",
        properties={
            "exclude_images": True,
            "use_goma": False,
            "packages": ["//src/examples:package"],
        },
    )

    filesystem_sizes_too_large = [
        {
            "name": "img-name",
            "value": 101,
            "limit": 100,
            "debug_instructions": "debug instructions",
        }
    ]
    yield (
        api.build.test(
            "storage_sparse_too_large",
            properties={"target": "x64"},  # specified to match out dir
        )
        + api.path.exists(
            api.path["start_dir"].join("out", "not-default", "filesystem_sizes.json")
        )
        + api.step_data(
            "check filesystem sizes.read filesystem sizes",
            api.file.read_json(json_content=filesystem_sizes_too_large),
        )
    )

    yield api.build.test(
        "product_with_cache_and_universe_packages",
        properties={
            "cache_packages": ["//packages:cache"],
            "universe_packages": ["//packages:default"],
        },
    )

    # Test case for generating build traces and bloaty analysis
    yield api.build.test(
        "upload_build_metrics", build_type="release", properties={"run_tests": True},
    ) + api.path.exists(
        api.path["start_dir"].join(
            "out", "not-default", "obj", "build", "images", "system.snapshot"
        )
    )

    # Test case for uploading filesystem sizes to BigQuery
    filesystem_sizes = [
        {"name": "img-name", "value": 1, "limit": 1},
        {"name": "other-img-name", "value": 1, "limit": 0},
    ]
    yield api.build.test(
        "upload_filesystem_sizes",
        properties={
            "gcs_bucket": "###fuchsia-build###",
            "target": "x64",  # specified to match out dir
        },
    ) + api.path.exists(
        api.path["start_dir"].join("out", "not-default", "filesystem_sizes.json")
    ) + api.step_data(
        "check filesystem sizes.read filesystem sizes",
        api.file.read_json(json_content=filesystem_sizes),
    )

    # Test case for skipping blobstats uploading if the blobstats script fails.
    yield api.build.test(
        "blobstats_fails", properties={"gcs_bucket": "###fuchsia-build###"},
    ) + api.step_data("upload build results.blobstats", retcode=255)

    # Test case for custom Clang toolchain.
    yield api.build.test(
        "clang_toolchain_from_cipd",
        properties={
            "build.clang_toolchain": {
                "type": "cipd",
                "instance": api.cipd.make_resolved_version(None),
            },
            "use_goma": False,
        },
    )
    yield api.build.test(
        "clang_toolchain_from_isolate",
        properties={
            "build.clang_toolchain": {"type": "isolated", "instance": "abc123"},
            "use_goma": False,
        },
    )

    # Test case for custom GCC toolchain.
    yield api.build.test(
        "gcc_toolchain_from_cipd",
        properties={
            "build.gcc_toolchain": {
                "type": "cipd",
                "instance": api.cipd.make_resolved_version(None),
            },
            "use_goma": False,
        },
    )
    yield api.build.test(
        "gcc_toolchain_from_isolate",
        properties={
            "build.gcc_toolchain": {"type": "isolated", "instance": "abc123"},
            "use_goma": False,
        },
    )

    # Test case for custom Rust toolchain.
    yield api.build.test(
        "rust_toolchain_from_cipd",
        properties={
            "build.rust_toolchain": {
                "type": "cipd",
                "instance": api.cipd.make_resolved_version(None),
            },
        },
    )
    yield api.build.test(
        "rust_toolchain_from_isolate",
        properties={
            "build.rust_toolchain": {"type": "isolated", "instance": "abc123"},
        },
    )

    # Test case for crash in Clang.
    yield api.build.test(
        "clang_crash_in_zircon",
        status="failure",
        properties={"gcs_bucket": "###fuchsia-build###"},
        create_shards=False,
    ) + api.step_data("build.ninja.zircon", retcode=1)

    yield api.build.test(
        "clang_crash_in_fuchsia",
        status="failure",
        properties={"gcs_bucket": "###fuchsia-build###"},
        create_shards=False,
    ) + api.step_data("build.ninja.fuchsia", retcode=1)

    yield api.build.test(
        "zbi_tests", properties={"build_generated_sources": True},
    ) + api.step_data(
        "read zbi test manifest", api.json.output([api.build.mock_zbi_test("arm64")]),
    )

    yield api.build.test(
        "zbi_tests_zircon", properties={"build_generated_sources": True},
    ) + api.step_data(
        "read zbi test manifest",
        api.json.output([api.build.mock_zbi_test("x64", override=True, zircon=True)]),
    )
