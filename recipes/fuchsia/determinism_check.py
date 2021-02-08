# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.infra.fuchsia import Fuchsia
from recipe_engine.recipe_api import Property

"""determinism_check.py - Runs two builds side-by-side and compares their
                          output to validate the build is deterministic.
"""

DEPS = [
    "fuchsia/build",
    "fuchsia/checkout",
    "fuchsia/fuchsia",
    "fuchsia/spec",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/file",
    "recipe_engine/futures",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = {
    "spec_remote": Property(
        kind=str,
        help="URL of the specs git repository",
        default="https://fuchsia.googlesource.com/integration",
    ),
}


def RunSteps(api, spec_remote):
    spec, spec_revision = api.fuchsia.setup_with_spec(
        spec_remote, api.buildbucket.build_input.gitiles_commit.id,
    )

    with api.step.nest("build 1"):
        b1_fut = api.futures.spawn(run_build, api, spec)

    with api.step.nest("build 2"):
        b2_fut = api.futures.spawn(run_build, api, spec)

    b1_blobs = b1_fut.result()
    b2_blobs = b2_fut.result()
    with api.step.nest("compare blobs"):
        compare_blobs(api, b1_blobs, b2_blobs)


def run_build(api, spec):
    """Performs a single build of fuchsia and retrieves blobs.json."""
    checkout = api.checkout.from_spec(spec.checkout, api.path.mkdtemp())
    build_results = api.build.from_spec(spec.build, checkout, pave=False)

    blobs_path = api.path.join(build_results.build_dir, "blobs.json")
    return api.file.read_json("reading blobs", blobs_path)


def compare_blobs(api, b1_blobs, b2_blobs):
    """Compares blob hashes between the two builds."""
    b1_blob_map = {blob["source_path"]: blob["merkle"] for blob in b1_blobs}
    b2_blob_map = {blob["source_path"]: blob["merkle"] for blob in b2_blobs}

    diffs = {}
    for blob in b1_blobs:
        path = blob["source_path"]
        b1_merkle = blob["merkle"]
        b2_merkle = b2_blob_map.get(path, "not found")

        if b1_merkle != b2_merkle:
            diffs[path] = {
                "b1_merkle": b1_merkle,
                "b2_merkle": b2_merkle,
            }

    for blob in b2_blobs:
        path = blob["source_path"]
        b2_merkle = blob["merkle"]
        b1_merkle = b1_blob_map.get(path, "not found")

        if b1_merkle != b2_merkle and not diffs.get(path):
            diffs[path] = {
                "b1_merkle": b1_merkle,
                "b2_merkle": b2_merkle,
            }

    if len(diffs) > 0:
        diffs_path = api.path.join(api.path.mkdtemp(), "diffs.json")
        api.file.write_json("write diffs.json", diffs_path, diffs)
        raise api.step.StepFailure(
            "blob hashes were different on %d paths, see diffs.json" % len(diffs)
        )


def GenTests(api):
    def spec_data():
        spec = Fuchsia(
            checkout=Fuchsia.Checkout(
                manifest="minimal",
                project="integration",
                remote="https://fuchsia.googlesource.com/manifest",
            ),
            build=Fuchsia.Build(
                variants=(),
                build_type="debug",
                board="boards/x64.gni",
                product="products/core.gni",
                target="x64",
                use_goma=True,
                fint_params_path="specs/core.fint.textproto",
                run_tests=False,
            ),
        )
        return api.spec.spec_loaded_ok(step_name="load spec.read spec", message=spec)

    properties = {
        "spec_remote": "https://fuchsia.googlesource.com/integration",
    }

    # Test case for deterministic builds.
    yield (
        api.checkout.test("deterministic build", tryjob=False)
        + api.build.test("test", create_shards=False)
        + spec_data()
        + api.step_data(
            "build 1.reading blobs",
            api.file.read_json([{"source_path": "/foo/bar", "merkle": "hash",}]),
        )
        + api.step_data(
            "build 2.reading blobs",
            api.file.read_json([{"source_path": "/foo/bar", "merkle": "hash",}]),
        )
        + api.properties(**properties)
    )

    # Test case where builds generate different numbers of blobs.
    yield (
        api.checkout.test("different number of blobs", tryjob=False, status="failure",)
        + api.build.test("test", create_shards=False, status="failure")
        + spec_data()
        + api.step_data("build 1.reading blobs", api.file.read_json([]))
        + api.step_data(
            "build 2.reading blobs",
            api.file.read_json([{"source_path": "/foo/bar", "merkle": "hash",}]),
        )
        + api.properties(**properties)
        + api.status_check.test("compare build blobs", status="failure")
    )

    # Test case where build artifacts differ.
    yield (
        api.checkout.test("different hashes", tryjob=False, status="failure")
        + api.build.test("test", create_shards=False, status="failure")
        + spec_data()
        + api.step_data(
            "build 1.reading blobs",
            api.file.read_json([{"source_path": "/foo/bar", "merkle": "hash",}]),
        )
        + api.step_data(
            "build 2.reading blobs",
            api.file.read_json([{"source_path": "/foo/bar", "merkle": "hash2",}]),
        )
        + api.properties(**properties)
        + api.status_check.test("compare build blobs", status="failure")
    )
