# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for extracting and uploading a kzip for Fuchsia."""

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/build",
    "fuchsia/checkout",
    "fuchsia/kythe",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/time",
]

PROPERTIES = {
    "board": Property(kind=str, help="Board to build"),
    "build_type": Property(kind=str, help="The build type"),
    "dry_run": Property(
        kind=bool, default=False, help="Whether to skip the final upload step",
    ),
    "gcs_bucket": Property(
        kind=str, help="GCS bucket for uploading extracted kzip for kythe indexing",
    ),
    "generate_compdb": Property(kind=bool, help="Whether to export a compdb from GN"),
    "gn_args": Property(kind=List(basestring), help="Extra args to pass to GN"),
    "manifest": Property(kind=str, help="Jiri manifest to use"),
    "packages": Property(kind=List(basestring), help="Packages to build"),
    "product": Property(kind=str, help="Product to build"),
    "remote": Property(kind=str, help="Remote manifest repository"),
    "fint_params_path": Property(
        kind=str, help="Path to a fint params file", default=None
    ),
    "target": Property(kind=str, help="Targets from which to generate a kzip",),
}

KYTHE_CORPUS = "fuchsia.googlesource.com/fuchsia"


def RunSteps(
    api,
    board,
    build_type,
    dry_run,
    gcs_bucket,
    generate_compdb,
    gn_args,
    manifest,
    packages,
    product,
    remote,
    fint_params_path,
    target,
):
    # Get a clean checkout of fuchsia.git
    fuchsia_dir = api.path["start_dir"].join("fuchsia")
    checkout = api.checkout.fuchsia_with_options(
        path=fuchsia_dir, build=api.buildbucket.build, manifest=manifest, remote=remote,
    )

    # Build so we have all the generated files.
    build_results = api.build.with_options(
        checkout=checkout,
        board=board,
        build_type=build_type,
        fint_set=bool(fint_params_path),
        generate_compdb=generate_compdb,
        gn_args=gn_args,
        packages=packages,
        product=product,
        fint_params_path=fint_params_path,
        target=target,
    )
    merged_compdb_path = build_results.gn_results.filtered_compdb([])

    with api.context(cwd=fuchsia_dir):
        revision = checkout.project("fuchsia")["revision"]
        commit_timestamp = int(api.time.time())
        kzip_name_with_revision = "fuchsia_%s_%s+%d.kzip" % (
            target,
            revision,
            commit_timestamp,
        )

    if dry_run:
        final_path = "testing/%s" % kzip_name_with_revision
    else:
        final_path = "prod/%s" % kzip_name_with_revision

    api.kythe.extract_and_upload(
        checkout_dir=fuchsia_dir,
        build_dir=build_results.fuchsia_build_dir,
        compdb_path=merged_compdb_path,
        corpus=KYTHE_CORPUS,
        gcs_bucket=gcs_bucket,
        gcs_filename=final_path,
        langs=("cxx", "rust"),
    )


def GenTests(api):
    def properties(**kwargs):
        props = {
            "manifest": "flower",
            "remote": "https://fuchsia.googlesource.com/integration",
            "target": "x64",
            "build_type": "debug",
            "product": "products/core.gni",
            "board": "boards/x64.gni",
            "gcs_bucket": "fuchsia-kythe",
            "fint_params_path": "specs/kythe.textproto",
            "packages": [],
            "generate_compdb": True,
            "gn_args": [],
        }
        props.update(kwargs)
        return api.properties(**props)

    yield api.status_check.test("basic") + properties()
    yield api.status_check.test("dry_run") + properties(dry_run=True)
