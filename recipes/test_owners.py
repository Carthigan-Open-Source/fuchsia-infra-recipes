# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for computing test owners, for use by Flake Fetcher

Reads a test manifest from GCS that's expected to be a list of JSON objects,
each of which contains a test name and the test's GN label.

Then the recipe uses a Fuchsia checkout to compute test owners and Monorail
components based on the nearest OWNERS file to the GN label. Finally, the
recipe uploads the owners data to another JSON file in GCS that Flake Fetcher
uses to assign bugs for flaky tests to the tests' owners and put the bugs in
the appropriate components.
"""

import re

from recipe_engine.recipe_api import Property

from RECIPE_MODULES.fuchsia.utils import memoize

DEPS = [
    "fuchsia/checkout",
    "fuchsia/gsutil",
    "fuchsia/status_check",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = {
    "manifest": Property(kind=str, help="Jiri manifest to use"),
    "remote": Property(kind=str, help="Remote manifest repository"),
    "test_manifest_gcs_bucket": Property(
        kind=str, help="GCS bucket to pull test manifest from"
    ),
    "test_manifest_path": Property(
        kind=str,
        help="Path to  within `test_manifest_gcs_bucket` to file mapping test names to GN labels",
    ),
    "owners_gcs_bucket": Property(kind=str, help="GCS bucket to upload test owners to"),
    "owners_path": Property(
        kind=str,
        help="Path within `owners_gcs_bucket` to upload the test owners manifest to",
    ),
}

# OWNERS file lines that match this regex (a very crude email matcher) will be
# considered to represent owners.
OWNER_REGEX = re.compile(r"^\S+@\S+$")

# OWNERS file lines that match this regex indicate Monorail bug components.
BUG_COMPONENT_REGEX = re.compile(r"^# COMPONENT: (\S+)$")


def RunSteps(
    api,
    manifest,
    remote,
    test_manifest_gcs_bucket,
    test_manifest_path,
    owners_gcs_bucket,
    owners_path,
):
    checkout_dir = api.path["start_dir"].join("checkout")
    with api.step.nest("checkout"), api.context(infra_steps=True):
        api.checkout.with_options(path=checkout_dir, manifest=manifest, remote=remote)

    test_manifest = api.gsutil.download(
        name="download test manifest",
        src_bucket=test_manifest_gcs_bucket,
        src=test_manifest_path,
        dest=api.json.output(),
    ).json.output

    test_owners = []

    for test in test_manifest:
        test_name, gn_label = test["test_name"], test["gn_label"]
        with api.step.nest(test_name) as presentation:
            owners, bug_components = find_owners(
                api, gn_label, checkout_dir, presentation
            )
        test_owners.append(
            {"test_name": test_name, "owners": owners, "components": bug_components}
        )

    api.gsutil.upload(
        name="upload test owners",
        src=api.json.input(test_owners),
        bucket=owners_gcs_bucket,
        dst=owners_path,
    )


def find_owners(api, gn_label, checkout_dir, presentation):
    """Find a test's owners and bug components given its GN label."""
    # Strip off toolchain, target name, and leading slashes.
    rel_test_dir = gn_label.split(":")[0].strip("/")

    next_dir_to_check = checkout_dir.join(*rel_test_dir.split("/"))
    while True:
        owners_file = next_dir_to_check.join("OWNERS")
        if not api.path.exists(owners_file):
            # Once we've reached the checkout root and failed to find an OWNERS
            # file, we can give up.
            if next_dir_to_check == checkout_dir:
                presentation.step_text = "no owners file"
                return [], []
            next_dir_to_check = api.path.abs_to_path(
                api.path.dirname(next_dir_to_check)
            )
            continue
        owners, bug_components = parse_owners(api, owners_file, checkout_dir)
        presentation.step_text = "".join(["\n" + owner for owner in owners])
        return owners, bug_components


@memoize
def parse_owners(api, owners_file, checkout_dir):
    """Given an OWNERS file, return a list of owners and bug components.

    Ignores any per-file owners, only returning owner emails that are on
    their own lines.
    """
    owners_file_contents = api.file.read_text(
        name="read //%s" % api.path.relpath(owners_file, checkout_dir),
        source=owners_file,
        test_data="\n".join(
            [
                "# This is an owners file",
                "",
                "per-file foo.txt = per-file-owner@example.com",
                "first-owner@example.com",
                "second-owner@example.com",
                "",
                "# COMPONENT: Infra>Platform",
                "# COMPONENT: Infra>Foundation",
            ]
        ),
    )
    owners = []
    bug_components = []
    for line in owners_file_contents.splitlines():
        line = line.strip()
        component_match = BUG_COMPONENT_REGEX.match(line)
        if component_match:
            bug_components.append(component_match.group(1))
        elif OWNER_REGEX.match(line):
            owners.append(line)
    return owners, bug_components


def GenTests(api):
    checkout_dir = api.path["start_dir"].join("checkout")

    properties = api.properties(
        manifest="fuchsia/flower",
        remote="https://fuchsia.googlesource.com/integration",
        test_manifest_gcs_bucket="tests",
        test_manifest_path="test_manifest.json",
        owners_gcs_bucket="owners",
        owners_path="test_owners.json",
    )

    test_manifest = api.step_data(
        "download test manifest",
        api.json.output(
            [
                {
                    "test_name": "fuchsia-pkg://fuchsia.com/zerocopy_tests",
                    "gn_label": "//src/lib/zerocopy:zerocopy_tests(//build/toolchain/fuchsia:x64)",
                },
                {
                    "test_name": "fuchsia-pkg://fuchsia.com/hello-world-rust-tests",
                    "gn_label": "//examples/hello_world/rust:hello-world-rust-tests_test_hello-world-rust-tests-component(//build/toolchain/fuchsia:x64)",
                },
            ]
        ),
    )

    yield (api.status_check.test("no_owners_file") + properties + test_manifest)

    yield (
        api.status_check.test("owners_files_empty")
        + properties
        + test_manifest
        + api.path.exists(checkout_dir.join("OWNERS"))
        + api.step_data(
            "fuchsia-pkg://fuchsia.com/zerocopy_tests.read //OWNERS",
            api.file.read_text("# This is an empty OWNERS file."),
        )
    )

    yield (
        api.status_check.test("owners_files_have_owners")
        + properties
        + test_manifest
        + api.path.exists(checkout_dir.join("src", "lib", "zerocopy", "OWNERS"))
        + api.path.exists(checkout_dir.join("OWNERS"))
    )
