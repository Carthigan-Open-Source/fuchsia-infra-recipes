# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for extracting and uploading a kzip for Fuchsia."""

from recipe_engine.config import Enum
from recipe_engine.post_process import DoesNotRun
from recipe_engine.recipe_api import Property

TARGETS = ("arm64", "x64")

BUILD_TYPES = ("debug", "release", "thinlto", "lto")

DEPS = [
    "fuchsia/build",
    "fuchsia/checkout",
    "fuchsia/git",
    "fuchsia/gsutil",
    "fuchsia/jiri",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
    "recipe_engine/time",
]

PROPERTIES = {
    "target": Property(
        kind=Enum(*TARGETS),
        help="Targets from which to generate a kzip",
        default="x64",
    ),
    "build_type": Property(
        kind=Enum(*BUILD_TYPES), help="The build type", default="debug"
    ),
    "product": Property(kind=str, help="Product to build", default="products/core.gni"),
    "board": Property(kind=str, help="Board to build", default="boards/x64.gni"),
    "gcs_bucket": Property(
        kind=str,
        help="GCS bucket for uploading extracted kzip for kythe indexing",
        default="fuchsia-kythe",
    ),
    "dry_run": Property(
        kind=bool, default=False, help="Whether to skip the final upload step",
    ),
}

KYTHE_CORPUS = "fuchsia.googlesource.com/fuchsia"


def RunSteps(api, target, build_type, product, board, gcs_bucket, dry_run):
    # Get a clean checkout of fuchsia.git
    fuchsia_dir = api.path["start_dir"].join("fuchsia")
    checkout = api.checkout.fuchsia_with_options(
        path=fuchsia_dir,
        build=api.buildbucket.build,
        manifest="flower",
        remote="https://fuchsia.googlesource.com/integration",
    )

    # Build so we have all the generated files.
    build_results = api.build.with_options(
        checkout=checkout,
        target=target,
        build_type=build_type,
        packages=(),
        product=product,
        board=board,
    )
    fuchsia_build_dir = build_results.fuchsia_build_dir

    # Run `gn gen --export-compile-commands` and merge the compdbs
    with api.step.nest("generate compdb"):
        gn_results = api.build.gen(
            checkout_root=fuchsia_dir,
            fuchsia_build_dir=fuchsia_build_dir,
            target=target,
            build_type=build_type,
            product=product,
            board=board,
            export_compdb=True,
        )
        merged_compdb_path = gn_results.filtered_compdb([])
        compdb_path = fuchsia_dir.join("compile_commands.json")
        api.file.copy("copy compdb to checkout dir", merged_compdb_path, compdb_path)

    # Fetch kythe binaries from CIPD
    cipd_dir = api.path["start_dir"].join("cipd")
    with api.step.nest("ensure packages"), api.context(infra_steps=True):
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("fuchsia/third_party/kythe", "latest")
        api.cipd.ensure(cipd_dir, pkgs)

    # Run `runextractor` on compile_commands.json
    kzip_dir = api.path["start_dir"].join("kythe-output")
    api.file.ensure_directory("cxx kzip", kzip_dir)
    with api.context(
        cwd=fuchsia_build_dir,
        env={
            "KYTHE_ROOT_DIRECTORY": fuchsia_dir,
            "KYTHE_OUTPUT_DIRECTORY": kzip_dir,
            "KYTHE_CORPUS": KYTHE_CORPUS,
        },
    ):
        api.step(
            "extract kzips",
            [
                cipd_dir.join("kythe", "tools", "runextractor"),
                "compdb",
                "-extractor",
                cipd_dir.join("kythe", "extractors", "cxx_extractor_static"),
                "-path",
                compdb_path,
            ],
            # TODO(fxbug.dev/56412): Address the ~3% of ~30k compile commands in
            # fuchsia.git that fail to extract with kythe's tool.
            # Allow non-zero exit status in case some compilations fail, because
            # `runextractor` produces valid output for all the commands that
            # succeed and returns exit code 1 if any fail.
            ok_ret=(0, 1),
        )

    # Merge kzips
    kzips = api.file.glob_paths("glob kzips", kzip_dir, "*.kzip")
    kzip_path = kzip_dir.join("fuchsia.kzip")

    def merge_kzips(name, kzips, output_path):
        cmd = [
            cipd_dir.join("kythe", "tools", "kzip"),
            "merge",
            "--output",
            output_path,
        ]
        for kzip in kzips:
            cmd.append(str(kzip))
        api.step(name, cmd)

    # First merge kzips in groups of 10k, to avoid overflowing the allowed
    # buffer for command line arguments.
    partitions = 0
    partition_size = 10000
    intermediary_kzips = []
    while partitions * partition_size < len(kzips):
        already_merged = partitions * partition_size
        to_be_merged = already_merged + partition_size
        intermediary_kzip = kzip_dir.join("fuchsia_%s.kzip" % partitions)
        intermediary_kzips.append(intermediary_kzip)
        merge_kzips(
            "merge next %s kzips (total %s)" % (partition_size, to_be_merged),
            kzips[already_merged:to_be_merged],
            intermediary_kzip,
        )
        partitions += 1

    # Then merge those resulting kzips together.
    merge_kzips("merge into final kzip", intermediary_kzips, kzip_path)

    if dry_run:
        return

    # Upload merged kzip to the GCS bucket where kythe expects to find it, so
    # that it can be indexed
    with api.step.nest("upload"), api.context(cwd=fuchsia_dir):
        # Name of upload target in GCS bucket
        revision = api.jiri.project(["fuchsia"]).json.output[0]["revision"]
        commit_timestamp = int(api.time.time())
        kzip_name_with_revision = "fuchsia_%s_%s+%d.kzip" % (
            target,
            revision,
            commit_timestamp,
        )
        api.gsutil.upload(
            gcs_bucket,  # bucket
            kzip_path,  # source
            "prod/%s" % kzip_name_with_revision,  # dest
            name="upload kzip %s" % revision,
        )


def GenTests(api):
    yield (api.status_check.test("basic") + api.properties(gcs_bucket="fuchsia-kythe"))
    yield api.test("dry_run") + api.properties(dry_run=True) + api.post_process(
        DoesNotRun, "upload"
    )
    yield api.test("kzips") + api.step_data(
        "glob kzips", api.file.glob_paths(["foo.kzip", "bar.kzip"])
    )
