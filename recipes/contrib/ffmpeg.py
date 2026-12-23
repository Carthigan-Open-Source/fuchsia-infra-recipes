# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building FFmpeg and uploading it and required source files."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.ffmpeg import InputProperties

from RECIPE_MODULES.fuchsia import (
    artifacts as artifacts_module,
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    checkout as checkout_module,
    cipd_util as cipd_util_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    file as file_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    artifacts: artifacts_module.API
    build: build_module.API
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    cas_util: cas_util_module.API
    checkout: checkout_module.API
    cipd_util: cipd_util_module.API
    context: context_module.API
    file: file_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

# Patterns of source code to include in the archive that this recipe produces.
# All relative to third_party/ffmpeg/src.
SRC_SOURCE_PATTERN = "lib*/*.h"

# Patterns of source code to include in the archive that this recipe produces.
# All relative to build/secondary/third_party/ffmpeg.
SECONDARY_SOURCE_PATTERN = "config/**/*"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
    )

    staging_dir = api.path.mkdtemp("ffmpeg")
    pkg_dir = staging_dir / "pkg"
    debug_dir = staging_dir / "debug"
    prebuilt_variants = set()

    # Build and archive for all targets before uploading any to avoid an
    # incomplete upload.
    for idx, b in enumerate(props.builds):
        api.artifacts.gcs_bucket = props.artifact_gcs_bucket
        with api.step.nest(f"{b.target}-{b.profile}"):
            # Create a unique namespace per-build since we may build and upload
            # more than once.
            api.artifacts.namespace = f"{api.buildbucket.build.id}_{int(idx)}"
            build_results = api.build.with_options(
                checkout=checkout,
                fint_params_path=b.fint_params_path,
                artifact_gcs_bucket=props.artifact_gcs_bucket,
                upload_namespace=api.artifacts.namespace,
            )
            assert build_results is not None
            if props.artifact_gcs_bucket:
                build_results.upload_artifacts()

            with api.context(infra_steps=True):
                shared_build_dir = build_results.build_dir.joinpath(
                    f"{b.target}-novariant-shared"
                )
                lib_dir = pkg_dir.joinpath(b.profile, b.target, "lib")
                api.file.ensure_directory("create lib dir", lib_dir)
                api.file.copy(
                    "copy libffmpeg.so", shared_build_dir / "libffmpeg.so", lib_dir
                )
                build_id = api.file.read_text(
                    "read stamp file",
                    shared_build_dir / "libffmpeg.so.build-id.stamp",
                    test_data="f01cc36fed7d1a4f",
                )
                build_id_dir = debug_dir / build_id[:2]
                api.file.ensure_directory("create debug dir", build_id_dir)
                api.file.copy(
                    "copy libffmpeg.so (debug)",
                    shared_build_dir.joinpath("lib.unstripped", "libffmpeg.so"),
                    build_id_dir.joinpath(build_id[2:] + ".debug"),
                )

                for variant in build_results.set_metadata.variants:
                    prebuilt_variants.add(variant)
                    with api.step.nest(variant):
                        shared_variant_build_dir = build_results.build_dir.joinpath(
                            f"{b.target}-{variant}-shared"
                        )
                        lib_variant_dir = lib_dir / variant
                        api.file.ensure_directory("create lib dir", lib_variant_dir)
                        api.file.copy(
                            "copy libffmpeg.so",
                            shared_variant_build_dir / "libffmpeg.so",
                            lib_variant_dir,
                        )
                        build_id = api.file.read_text(
                            "read stamp file",
                            shared_variant_build_dir.joinpath(
                                "libffmpeg.so.build-id.stamp"
                            ),
                            test_data="f01cc36fed7d1a4f",
                        )
                        build_id_dir = debug_dir / build_id[:2]
                        api.file.ensure_directory("create debug dir", build_id_dir)
                        api.file.copy(
                            "copy libffmpeg.so (debug)",
                            shared_variant_build_dir.joinpath(
                                "lib.unstripped", "libffmpeg.so"
                            ),
                            build_id_dir.joinpath(build_id[2:] + ".debug"),
                        )

    ffmpeg_src_dir = checkout.root_dir.joinpath("third_party", "ffmpeg", "src")
    include_dir = pkg_dir.joinpath("pkg", "ffmpeg", "include")

    # Copy include files from third_party/ffmpeg/src (Chromium ffmpeg repo).
    with api.step.nest("copy headers"):
        paths = api.file.glob_paths(
            "glob src paths",
            ffmpeg_src_dir,
            SRC_SOURCE_PATTERN,
            test_data=["libavcodec/avcodec.h"],
        )
        # Avoid ensuring directories more than once. Step overhead is about 125ms,
        # and some directories are ensured > 500 times.
        ensured = set()
        for srcpath in paths:
            if api.path.isdir(srcpath):  # pragma: no cover
                continue
            relpath = api.path.relpath(srcpath, ffmpeg_src_dir)
            dstpath = include_dir / relpath
            dirname = api.path.dirname(dstpath)
            if dirname not in ensured:
                api.file.ensure_directory(f"ensure {dirname}", dirname)
                ensured.add(dirname)
            api.file.copy(f"copy {relpath}", srcpath, dstpath)

    ffmpeg_secondary_dir = checkout.root_dir.joinpath(
        "build", "secondary", "third_party", "ffmpeg"
    )
    include_fuchsia_dir = pkg_dir.joinpath("pkg", "ffmpeg", "include", "fuchsia")

    # Copy include files from build/secondary/third_party/ffmpeg (Fuchsia ffmpeg repo).
    # We copy to ffmpeg/include/fuchsia (rather than ffmpeg/include) to match the previous
    # layout.
    with api.step.nest("copy secondary headers"):
        paths = api.file.glob_paths(
            "glob src files",
            ffmpeg_secondary_dir,
            SECONDARY_SOURCE_PATTERN,
            test_data=["config/default/x64/config.h"],
        )
        # Avoid ensuring directories more than once. Step overhead is about 125ms,
        # and some directories are ensured > 500 times.
        ensured = set()
        for srcpath in paths:
            if api.path.isdir(srcpath):  # pragma: no cover
                continue
            relpath = api.path.relpath(srcpath, ffmpeg_secondary_dir)
            dstpath = include_fuchsia_dir / relpath
            dirname = api.path.dirname(dstpath)
            if dirname not in ensured:
                api.file.ensure_directory(f"ensure {dirname}", dirname)
                ensured.add(dirname)
            api.file.copy(f"copy {relpath}", srcpath, dstpath)

    docs_dir = pkg_dir.joinpath("pkg", "ffmpeg", "docs")
    api.file.ensure_directory("create docs dir", docs_dir)

    # Copy CREDITS.fuchsia and LICENSE.md from build/secondary/third_party/ffmpeg. If the Fuchsia
    # ffmpeg repo moves to third_party/ffmpeg, this must be changed to third_party/ffmpeg.
    api.file.copy(
        "copy credits",
        ffmpeg_secondary_dir / "CREDITS.fuchsia",
        docs_dir / "CREDITS.fuchsia",
    )
    api.file.copy(
        "copy license",
        ffmpeg_secondary_dir / "LICENSE.md",
        docs_dir / "LICENSE.md",
    )

    # Create prebuilt_variants.json that includes a list of prebuilt variants.
    prebuilt_variants_dest = pkg_dir / "prebuilt_variants.json"
    api.file.write_json(
        "create prebuilt_variants.json",
        prebuilt_variants_dest,
        {"prebuilt_variants": sorted(prebuilt_variants)},
    )

    # Upload files to CAS for debugging.
    api.cas_util.upload(pkg_dir, step_name="archive pkg")
    api.cas_util.upload(debug_dir, step_name="archive debug")

    if api.buildbucket_util.is_dev_or_try:
        return

    with api.context(infra_steps=True):
        project = checkout.project("integration")

    # Upload files to CIPD.
    api.cipd_util.upload_package(
        "fuchsia/lib/ffmpeg/fuchsia",
        pkg_dir,
        search_tag={"git_revision": project["revision"]},
        repository=project["remote"],
    )
    api.cipd_util.upload_package(
        "fuchsia/lib/ffmpeg/fuchsia-debug-symbols",
        debug_dir,
        search_tag={"git_revision": project["revision"]},
        repository=project["remote"],
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties() -> recipe_test_api.TestData:
        return api.properties(
            InputProperties(
                manifest="third_party/ffmpeg",
                remote="https://fuchsia.googlesource.com/integration",
                builds=[
                    {
                        "profile": "default",
                        "target": "arm64",
                        "fint_params_path": "fint_params/ffmpeg-arm64.textproto",
                    },
                    {
                        "profile": "max",
                        "target": "arm64",
                        "fint_params_path": "fint_params/ffmpeg-arm64.textproto",
                    },
                    {
                        "profile": "default",
                        "target": "x64",
                        "fint_params_path": "fint_params/ffmpeg-x64.textproto",
                    },
                    {
                        "profile": "max",
                        "target": "x64",
                        "fint_params_path": "fint_params/ffmpeg-x64.textproto",
                    },
                ],
                artifact_gcs_bucket="fuchsia-artifacts",
            )
        )

    yield (
        api.buildbucket_util.test("default", repo="third_party/ffmpeg") + properties()
    )
    yield (
        api.buildbucket_util.test("cq", tryjob=True, repo="third_party/ffmpeg")
        + properties()
    )
    yield (
        api.buildbucket_util.test("secondary_headers_dedup", repo="third_party/ffmpeg")
        + properties()
        + api.step_data(
            "copy secondary headers.glob src files",
            api.file.glob_paths(
                [
                    "config/default/x64/config.h",
                    "config/default/x64/avconfig.h",
                    "config/max/arm64/config.h",
                ]
            ),
        )
        + api.post_check(
            post_process.MustRun,
            "copy secondary headers.ensure [CLEANUP]/ffmpeg_tmp_1/pkg/pkg/ffmpeg/include/fuchsia/config/default/x64",
            "copy secondary headers.ensure [CLEANUP]/ffmpeg_tmp_1/pkg/pkg/ffmpeg/include/fuchsia/config/max/arm64",
            "copy secondary headers.copy config/default/x64/config.h",
            "copy secondary headers.copy config/default/x64/avconfig.h",
            "copy secondary headers.copy config/max/arm64/config.h",
        )
        + api.post_check(
            post_process.DoesNotRun,
            "copy secondary headers.ensure [CLEANUP]/ffmpeg_tmp_1/pkg/pkg/ffmpeg/include/fuchsia/config/default/x64 (2)",
        )
        + api.post_process(post_process.DropExpectation)
    )
