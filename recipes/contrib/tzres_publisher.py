# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""A publisher for timezone resources

Publishes a CIPD package based on the latest timezone data published
in the ICU data repository.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipe_engine import result as result_pb2

# See here for the input parameters to this recipe. They will become properties
# in the 'prop' parameter of RunSteps(api, props) below.
from PB.recipes.fuchsia.contrib.tzres_publisher import InputProperties

from RECIPE_MODULES.fuchsia import (
    cipd_resolver as cipd_resolver_module,
    cipd_util as cipd_util_module,
    git_checkout as git_checkout_module,
    issuetracker as issuetracker_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    file as file_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd_resolver: cipd_resolver_module.API
    cipd_util: cipd_util_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    issuetracker: issuetracker_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    file: file_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

# The title of a bug to be filed.
BUG_SUMMARY = "action required: publish time zone update, version {version}"

# The body of a bug to be filed.
BUG_DESCRIPTION = """A new time zone data version was released: {version}.

These need to be rolled, built and patched into all current and future Fuchsia
releases.

----
This is a semi-automated process. It requires manual action, starting from the
point in the link below.

https://fuchsia.dev/internal/intree/development/update-time-zone-definitions?hl=en#2_update_pinned_versions

As the process becomes more automated, the manual part will shrink and possibly
disappear altogether.
"""


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    # Check out timezone data.
    tmp_root_dir = api.path.cleanup_dir
    repo_dir, rev = api.git_checkout(repo=props.repo)
    tzdata_dirs = repo_dir.joinpath("tzdata", "icunew")
    # Directory names in tzdata_dirs are the tzdata versions we're after.
    # Let's find the latest one.
    tzdata_versions = []
    listdir = api.file.listdir(name="list tzdata version directory", source=tzdata_dirs)
    for one_dir in listdir:
        # We should check whether `dir` is a directory.
        tzdata_versions.append(api.path.basename(one_dir))

    # Determine the "latest" version.
    tzdata_versions.sort()
    latest_version = tzdata_versions[-1]
    api.step.empty("latest from git: {} at rev: {}".format(latest_version, rev))

    # The tag to use to build the tzdata CIPD package.
    tag_name = "version:{}".format(latest_version)
    package_name = props.tzdata_cipd_package_name
    cipd_package = api.cipd_resolver.resolve_common_tags(
        ref="latest",
        tag_name="version",
        packages=[package_name],
    )
    api.step.empty("from cipd: {}".format(cipd_package))

    # Check if we already have this version in CIPD.
    if tag_name in cipd_package:
        api.step.empty(
            "package {} with version {} already is in CIPD".format(
                package_name, latest_version
            )
        )
        return result_pb2.RawResult(
            summary_markdown="CIPD package already up-to-date.",
            status=common_pb2.SUCCESS,
        )

    # Build the cipd package.
    # Copy the files to a temporary directory.
    staging_dir = tmp_root_dir / "staging_dir"
    api.file.ensure_directory(
        name="create staging dir",
        dest=staging_dir,
    )

    license_file_src = repo_dir / "LICENSE"
    license_file_dest = staging_dir / "LICENSE"
    api.file.copy(
        name="staging LICENSE",
        source=license_file_src,
        dest=license_file_dest,
    )

    tzdata_dir = tzdata_dirs / latest_version
    for filename in ["metaZones.res", "timezoneTypes.res", "zoneinfo64.res"]:
        src_file = tzdata_dir.joinpath(
            props.icu_data_version, props.endianness, filename
        )
        dest_file = staging_dir / filename

        api.file.copy(
            name="staging: {}".format(filename), source=src_file, dest=dest_file
        )

    # upload the cipd package
    api.cipd_util.upload_package(
        pkg_name=props.tzdata_cipd_package_name,
        pkg_root=staging_dir,
        search_tag={"version": latest_version},
    )

    # file bug for updates
    try:
        api.issuetracker.file_bug(
            step_name="file IssueTracker bug",
            summary=BUG_SUMMARY.format(version=latest_version),
            description=BUG_DESCRIPTION.format(version=latest_version),
            # Component ID for rvos > Fuchsia > Platform > i18n.
            component_id=1408228,
        )
    except api.step.StepFailure:  # pragma: no cover
        # TODO(https://fxbug.dev/572032566): Do not fail the build after
        # uploading the CIPD package if IssueTracker API is disabled for the
        # builder's service account project.
        pass
    return None


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        props = {
            "repo": "https://host/foo",
            "tzdata_cipd_package_name": "fuchsia/third_party/tzres",
            "icu_data_version": "44",
            "endianness": "le",
        }
        props.update(**kwargs)
        return api.properties(InputProperties(**props))

    yield (
        api.test("package_up_to_date")
        + properties()
        + api.step_data(
            "list tzdata version directory",
            api.file.listdir(["2022b", "2022", "2022a1", "2021"]),
        )
        + api.step_data("resolve common tags", api.json.output(["version:2022b"]))
    )

    yield (
        api.test("package_out_of_date")
        + properties()
        + api.step_data(
            "list tzdata version directory",
            api.file.listdir(["2022b", "2022", "2022a1", "2021"]),
        )
        + api.step_data("resolve common tags", api.json.output(["version:2022a1"]))
    )
