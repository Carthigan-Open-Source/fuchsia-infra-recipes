# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe that keeps the commit ID of the ICU library in sync with Chromium.

Roughly, the recipe will check which version of Chromium is used in the Fuchsia
tree, then figure out the commit ID of the ICU dependency that is currently used
in that version of Chromium.

If that commit ID is different from the one used in Fuchsia, this recipe
auto-rolls to update the commit ID in Fuchsia to that found in use
in Chromium.
"""

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2

# See here for the input parameters to this roller. They will become properties
# in the 'prop' parameter of RunSteps(api, props) below.
from PB.recipes.fuchsia.contrib.icu_chromium_roller import InputProperties

import re

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/checkout",
    "fuchsia/git",
    "fuchsia/gitiles",
    "fuchsia/jiri",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = InputProperties

# The URL of the public Chromium repository.
# Unlikely to change.
CHROMIUM_REMOTE = "https://chromium.googlesource.com/chromium/src"

# This is the commit message that the auto-roller will use to commit the
# changes made by this builder.
COMMIT_MESSAGE = """\
[roll] Update {element} from {old} to {new}

Based on: {chromium_branch}

**NOTE**: If this change breaks your roll, to fix your roll
just revert this change.
"""


def RunSteps(api, props):
    web_engine_checkout_dir = jiri_checkout(api, props.web_engine_checkout_params)
    fuchsia_checkout_dir = jiri_checkout(api, props.fuchsia_checkout_params)

    # The version tag you get is of the form 'version:100.1222.33.4'. So
    # we need to parse the Chromium tag out.
    with api.context(cwd=web_engine_checkout_dir):
        chromium_ref = api.jiri.read_manifest_element(
            # TODO(fxbug.dev/354032855): Delete `removeprefix()` call after
            # removing "integration/" prefix from the properties.
            manifest=web_engine_checkout_dir / props.web_engine_manifest_path,
            element_type="package",
            element_name=props.web_engine_element_name,
        )["version"]
    chromium_branch = chromium_ref.removeprefix("version:")

    with api.step.nest("find ICU commit ID in chromium"):
        deps_contents = api.gitiles.fetch(
            host="chromium.googlesource.com",
            project="chromium/src",
            path="DEPS",
            ref=chromium_branch,
            step_name="get chromium DEPS",
        ).decode("utf-8")
        with api.step.nest("parse commit ID"):
            chromium_icu_commit_id = extract_revision_from_deps(api, deps_contents)

    with api.context(cwd=fuchsia_checkout_dir):
        fuchsia_icu_commit_id = api.jiri.read_manifest_element(
            manifest=fuchsia_checkout_dir / props.icu_manifest,
            element_type="project",
            element_name=props.icu_project_name,
        )["revision"]

    api.step.empty("chromium ICU commit ID", step_text=chromium_icu_commit_id)
    api.step.empty("fuchsia ICU commit ID", step_text=fuchsia_icu_commit_id)

    if fuchsia_icu_commit_id == chromium_icu_commit_id:
        api.step.empty("ICU commit IDs are identical: nothing to roll")
        return api.auto_roller.nothing_to_roll()

    cipd_packages_with_icu = props.cipd_packages_with_icu
    if len(cipd_packages_with_icu) > 1:
        start_dir_path = api.path.start_dir
        with api.step.nest("Checking CIPD packages with ICU"):
            pkgs = api.cipd.EnsureFile()
            # Ensuring the "sdk" package might last a while.
            pkgs.add_package("fuchsia/sdk/core/${platform}", "latest", "sdk")
            # Download all packages named in the properties.
            for pkg_and_name in cipd_packages_with_icu:
                dir_name = "dir_{}".format(pkg_and_name.fuchsia_far_name)
                pkgs.add_package(
                    pkg_and_name.cipd_package_path,
                    pkg_and_name.ref or chromium_ref,
                    dir_name,
                )
            api.cipd.ensure(start_dir_path, pkgs)
        sdk_dir_path = start_dir_path / "sdk"
        far_tool_path = sdk_dir_path / "tools" / "x64" / "far"
        last_icudtl_blob_id = None
        # Descend into each package
        for pkg_and_name in cipd_packages_with_icu:
            fuchsia_far_name = pkg_and_name.fuchsia_far_name
            package_dir_path = start_dir_path / "dir_{}".format(fuchsia_far_name)
            with api.context(cwd=package_dir_path):
                api.step(
                    "Extracting meta.far from {}".format(fuchsia_far_name),
                    [
                        far_tool_path,
                        "extract-file",
                        "--archive={}".format(pkg_and_name.fuchsia_far_name),
                        "--file=meta.far",
                        # Just leave the file in this directory, it should not interfere with anything.
                        "--output=meta.far",
                    ],
                )
                output = api.step(
                    "examining meta far contents for {}".format(fuchsia_far_name),
                    [
                        far_tool_path,
                        "cat",
                        "--archive=meta.far",
                        "--file=meta/contents",
                    ],
                    stdout=api.raw_io.output_text(),
                ).stdout
                blob_id = icudtl_blob_id_from_meta_contents(api, output)
                if not last_icudtl_blob_id:
                    last_icudtl_blob_id = blob_id
                if last_icudtl_blob_id != blob_id:
                    api.step.empty("petals not yet rolled: will wait")
                    return api.auto_roller.nothing_to_roll()

    # If there is something to roll, update the manifest with the new commit ID,
    # and commit that change.
    commit_dir = None
    with api.context(cwd=fuchsia_checkout_dir):
        # TODO(349843088) Delete edit_manifest call once submodules are source-of-truth.
        try:
            api.jiri.edit_manifest(
                manifest=props.icu_manifest,
                projects=[(props.icu_project_name, chromium_icu_commit_id)],
            )
            # If editing a Jiri manifest, the change will be in the integration repository.
            commit_dir = fuchsia_checkout_dir / props.fuchsia_checkout_params.project
        except api.step.StepFailure:
            with api.context(cwd=fuchsia_checkout_dir):
                api.git.submodule_update(
                    paths=props.icu_submodule_path,
                    # We don't initialize submodules during the checkout. `git
                    # submodule update` doesn't work on uninitialized submodules, so we
                    # have to initialize the submodules that we're rolling.
                    init=True,
                    # Don't bother fetching objects.
                    fetch=False,
                )
                api.git.fetch("origin", refspec=chromium_icu_commit_id)
                api.git.raw_checkout(ref="FETCH_HEAD")
                # If updating a submodule pin, the change will be in the checkout
                # root repository (fuchsia.git).
                commit_dir = fuchsia_checkout_dir

    commit_message = COMMIT_MESSAGE.format(
        element=props.icu_project_name,
        old=fuchsia_icu_commit_id,
        new=chromium_icu_commit_id,
        chromium_branch=chromium_branch,
    )
    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=commit_dir,
        commit_message=commit_message,
    )

    return api.auto_roller.raw_result(change)


def jiri_checkout(api, params: InputProperties.CheckoutParams):
    return api.checkout.with_options(
        manifest=params.manifest,
        remote=params.remote,
        project=params.project,
        build_input=build_pb2.Build.Input(),
        fetch_packages=False,
        step_name=f"checkout {params.remote}",
    )


# The content marker in meta/contents denoting a line item containing the
# blob ID for the file icudtl.dat, which contains the ICU data. The line
# should look like:
# "some_optional_prefix/icudtl.dat=deadbeeffeeddeed"
ICUDTL_STR = "icudtl.dat="


def icudtl_blob_id_from_meta_contents(api, meta_contents):
    """Extracts the blob ID associated with icudtl.dat from meta_contents

    Args:
      api (RecipeApi): Recipe API object
      meta_contents (string): The meta/contents file represented as a string.

    Returns:
      string: the found blob ID.
    """
    lines = meta_contents.split("\n")
    icudtl_lines = [line for line in lines if ICUDTL_STR in line]
    if not icudtl_lines:
        raise api.step.InfraFailure("no matching lines: {}".format(icudtl_lines))
    if len(icudtl_lines) > 1:
        raise api.step.InfraFailure("found more than one icudtl.dat in meta/contents")
    icudtl_line = icudtl_lines[0]
    # Splits into [ 'some_optional_prefix/', 'icudtl.dat=', 'deadbeeffeeddeed' ]
    blob_id = icudtl_line.partition(ICUDTL_STR)[2].strip()
    if len(blob_id) != 64:
        raise api.step.InfraFailure("blob ID malformed: '{}'".format(blob_id))
    return blob_id


def extract_revision_from_deps(api, contents):
    """Extracts the dependency version from a DEPS file for the ICU library.

    Assumes that the DEPS file has a particular format, see below.

    Args:
      api (RecipeApi): Recipe API object.
      contents (str): String contents of a DEPS file.

    Returns:
      A String containing the revision.
    """

    # Example:
    # 'src/third_party/icu':
    #     Var('chromium_git') + '/chromium/deps/icu.git' + '@' + 'da07448619763d1cde255b361324242646f5b268',
    m = re.search(
        r"/chromium/deps/icu\.git.*\b(?P<revision>[0-9a-f]{40})\b",
        contents,
    )
    if m:
        return m.group("revision")
    raise api.step.InfraFailure("failed to find ICU revision in DEPS")


def GenTests(api):
    def deps_contents(commit_id):
        """Returns a snippet of chromium/DEPS

        The snippet is not a complete file, but contains just the pattern that
        is likely to match, plus some additional context around it to ensure
        other code does not confuse the regex matcher.

        This is not super-robust, instead we are betting that the format of
        the DEPS file won't change significantly and frequently.
        """

        TEMPLATE = """
...
      'src/third_party/hunspell_dictionaries':
        Var('chromium_git') + '/chromium/deps/hunspell_dictionaries.git' + '@' + '41cdffd71c9948f63c7ad36e1fb0ff519aa7a37e',
      'src/third_party/icu':
        Var('chromium_git') + '/chromium/deps/icu.git' + '@' + '{commit_id}',
      'src/third_party/icu4j': {{
          'packages': [
              {{
                  'package': 'chromium/third_party/icu4j',
                  'version': 'e87e5bed2b4935913ee26a3ebd0b723ee2344354',
              }},
          ],
          'condition': 'checkout_android',
          'dep_type': 'cipd',
      }},
...
    """
        return TEMPLATE.format(commit_id=commit_id)

    def properties(**kwargs):
        """Sample values of the roller's properties."""
        props = {
            "icu_project_name": "chromium/deps/icu@test",
            "web_engine_manifest_path": "internal/third_party/chromium/nest_sd_canary",
            "fuchsia_checkout_params": {
                "remote": "sso://foo/integration",
                "project": "integration",
                "manifest": "man",
            },
            "web_engine_checkout_params": {
                "remote": "sso://foo/other-integration",
                "project": "other-integration",
                "manifest": "man",
            },
            "web_engine_element_name": "chrome_internal/fuchsia_nest_sd/web_engine/amd64/web_engine",
            "icu_manifest": "fuchsia/third_party/icu",
        }
        props.update(**kwargs)
        return api.properties(**props)

    def fuchsia_icu_commit_id(commit_id):
        """Returns a part of the JIRI response relevant for our decision-making."""
        return {
            "revision": commit_id,
        }

    def test_setup(**kwargs):
        return api.jiri.read_manifest_element(
            element_name="chrome_internal/fuchsia_nest_sd/web_engine/amd64/web_engine",
            test_output={"version": "version:100.0.0.42"},
        ) + properties(**kwargs)

    def fetch_chromium_with_commit_id(commit_id):
        return api.gitiles.fetch(
            "find ICU commit ID in chromium.get chromium DEPS",
            deps_contents(commit_id).encode(),
        )

    def fetch_fuchsia_with_commit_id(commit_id):
        return api.jiri.read_manifest_element(
            element_name="chromium/deps/icu@test",
            test_output=fuchsia_icu_commit_id(commit_id),
        )

    def meta_far_contents(name, contents):
        return api.step_data(name, stdout=api.raw_io.output_text(contents))

    one_commit_id = "a" * 40

    another_commit_id = "b" * 40

    # When commit IDs are the same, the run stops and declares success.
    yield (
        api.test("same_commit_ids")
        + test_setup()
        + fetch_chromium_with_commit_id(one_commit_id)
        # The same commit ID as above.
        + fetch_fuchsia_with_commit_id(one_commit_id)
    )

    yield (
        api.test("different_commit_ids")
        + test_setup()
        + fetch_chromium_with_commit_id(another_commit_id)
        # A commit ID that is different from above.
        + fetch_fuchsia_with_commit_id(one_commit_id)
        + api.auto_roller.success()
    )

    yield (
        api.test("different_commit_ids_dry_run")
        + test_setup()
        + fetch_chromium_with_commit_id(another_commit_id)
        + fetch_fuchsia_with_commit_id(one_commit_id)
        + properties(
            roll_options={"dry_run": True, "remote": "foo"},
        )
        + api.auto_roller.dry_run_success()
    )

    yield (
        api.test(
            "garbled_chromium_deps",
            status="INFRA_FAILURE",
        )
        + test_setup()
        + fetch_chromium_with_commit_id("not-well-formed-ID")
    )

    yield (
        api.test("edit_manifest_failure")
        + test_setup()
        + fetch_chromium_with_commit_id(another_commit_id)
        # A commit ID that is different from above.
        + fetch_fuchsia_with_commit_id(one_commit_id)
        + api.step_data(
            "jiri edit",
            retcode=1,
        )
        + api.auto_roller.success()
    )

    one_blob_id = "a" * 64

    another_blob_id = "b" * 64

    yield (
        api.test("blob_id_comparison_no_content_1", status="INFRA_FAILURE")
        + test_setup(
            cipd_packages_with_icu=[
                {
                    "cipd_package_path": "dir1/a",
                    "fuchsia_far_name": "archive_1far",
                },
                {
                    "cipd_package_path": "dir2/b",
                    "fuchsia_far_name": "archive_2far",
                },
            ]
        )
        + fetch_chromium_with_commit_id(another_commit_id)
        + fetch_fuchsia_with_commit_id(one_commit_id)
        + meta_far_contents("examining meta far contents for archive_1far", "nothing\n")
    )

    yield (
        api.test("blob_id_comparison_no_content_2", status="INFRA_FAILURE")
        + test_setup(
            cipd_packages_with_icu=[
                {
                    "cipd_package_path": "dir1/a",
                    "fuchsia_far_name": "archive_1far",
                    "ref": "stable",
                },
                {
                    "cipd_package_path": "dir2/b",
                    "fuchsia_far_name": "archive_2far",
                    "ref": "latest",
                },
            ]
        )
        + fetch_chromium_with_commit_id(another_commit_id)
        + fetch_fuchsia_with_commit_id(one_commit_id)
        + meta_far_contents(
            "examining meta far contents for archive_1far",
            "prefix/icudtl.dat={}\n".format(one_blob_id),
        )
        + meta_far_contents("examining meta far contents for archive_2far", "nothing\n")
    )

    yield (
        api.test("blob_id_comparison_mismatching_content")
        + test_setup(
            cipd_packages_with_icu=[
                {
                    "cipd_package_path": "dir1/a",
                    "fuchsia_far_name": "archive_1far",
                },
                {
                    "cipd_package_path": "dir2/b",
                    "fuchsia_far_name": "archive_2far",
                    "ref": "latest",
                },
            ]
        )
        + fetch_chromium_with_commit_id(another_commit_id)
        + fetch_fuchsia_with_commit_id(one_commit_id)
        + meta_far_contents(
            "examining meta far contents for archive_1far",
            "prefix/icudtl.dat={}\n".format(one_blob_id),
        )
        + meta_far_contents(
            "examining meta far contents for archive_2far",
            "prefix2/icudtl.dat={}\n".format(another_blob_id),
        )
    )

    yield (
        api.test("blob_id_comparison_too_much_content", status="INFRA_FAILURE")
        + test_setup(
            cipd_packages_with_icu=[
                {
                    "cipd_package_path": "dir1/a",
                    "fuchsia_far_name": "archive_1far",
                    "ref": "stable",
                },
                {
                    "cipd_package_path": "dir2/b",
                    "fuchsia_far_name": "archive_2far",
                    "ref": "stable",
                },
            ]
        )
        + fetch_chromium_with_commit_id(another_commit_id)
        + fetch_fuchsia_with_commit_id(one_commit_id)
        + meta_far_contents(
            "examining meta far contents for archive_1far",
            "prefix/icudtl.dat={}\nprefix2/icudtl.dat={}\n".format(
                one_blob_id, another_blob_id
            ),
        )
    )

    yield (
        api.test("blob_id_comparison_malformed_blob_id", status="INFRA_FAILURE")
        + test_setup(
            cipd_packages_with_icu=[
                {
                    "cipd_package_path": "dir1/a",
                    "fuchsia_far_name": "archive_1far",
                    "ref": "stable",
                },
                {
                    "cipd_package_path": "dir2/b",
                    "fuchsia_far_name": "archive_2far",
                    "ref": "stable",
                },
            ]
        )
        + fetch_chromium_with_commit_id(another_commit_id)
        + fetch_fuchsia_with_commit_id(one_commit_id)
        + meta_far_contents(
            "examining meta far contents for archive_1far",
            "prefix/icudtl.dat=malformed_blob_id\n",
        )
    )

    yield (
        api.test("blob_id_comparison_matching_content")
        + test_setup(
            cipd_packages_with_icu=[
                {
                    "cipd_package_path": "dir1/a",
                    "fuchsia_far_name": "archive_1far",
                    "ref": "stable",
                },
                {
                    "cipd_package_path": "dir2/b",
                    "fuchsia_far_name": "archive_2far",
                    "ref": "stable",
                },
            ]
        )
        + fetch_chromium_with_commit_id(another_commit_id)
        + fetch_fuchsia_with_commit_id(one_commit_id)
        + meta_far_contents(
            "examining meta far contents for archive_1far",
            "prefix/icudtl.dat={}\n".format(one_blob_id),
        )
        + meta_far_contents(
            "examining meta far contents for archive_2far",
            "prefix2/icudtl.dat={}\n".format(one_blob_id),
        )
        + fetch_chromium_with_commit_id(another_commit_id)
        + fetch_fuchsia_with_commit_id(one_commit_id)
        + api.auto_roller.success()
    )
