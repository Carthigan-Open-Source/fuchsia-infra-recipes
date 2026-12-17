# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# A general-purpose recipe for uploading third-party prebuilts to CIPD.
#
# This recipe assumes that
# (1) everything needed to produce a prebuilt can be obtained from a given
#     jiri checkout.
# (2) in that checkout, a JSON file of "contents" is found that describes all
#     of the file i/o that the recipe should perform from the checkout to a
#     staging directory. The schema is that of CONTENTS_JSON_TEST_DATA below.
# (3) also in that checkout, there is a script that takes a single positional
#     argument of a directory that it is meant to populate; this directory
#     will be uploaded to CIPD after script invocation. The script may assume
#     that the above staging directory will be set as its CWD.
#

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.third_party_prebuilts import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    checkout as checkout_module,
    cipd_util as cipd_util_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    file as file_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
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
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

CONTENTS_JSON_TEST_DATA = [
    {
        # `destination` is a directory relative to the packing directory.
        "destination": "baz",
        # `files` is a list of files to move to `destination`, each relative to
        # the checkout root,
        "files": ["data/bar.txt", "data/foo.json"],
    },
]


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout = api.checkout.with_options(
        manifest=props.manifest,
        remote=props.remote,
        project=props.project,
    )
    revision = checkout.project(props.project)["revision"]

    staging_dir = api.path.mkdtemp("3p_prebuilts.staging")

    with api.step.nest("gather contents"):
        contents = api.file.read_json(
            f"read {api.path.basename(props.content_manifest)}",
            checkout.root_dir / props.content_manifest,
            test_data=CONTENTS_JSON_TEST_DATA,
        )
        for entry in contents:
            rel_dest = entry["destination"]
            dest = staging_dir / rel_dest
            with api.step.nest(rel_dest if rel_dest else "."):
                api.file.ensure_directory(f"ensure {rel_dest}", dest)
                for rel_src in entry["files"]:
                    src = checkout.root_dir / rel_src
                    api.file.copy(f"copy {rel_src}", src, dest)

    output_dir = api.path.mkdtemp("3p_prebuilts.output")
    with api.context(cwd=staging_dir):
        api.step(
            "pack contents", [checkout.root_dir / props.packing_script, output_dir]
        )

    with api.step.nest(props.cipd_pkg_name):
        # TODO(b/395945714): Migrate to new upload_to_cipd prop once builder configs are updated
        if api.buildbucket_util.is_dev_or_try or props.dry_run:
            api.cas_util.upload(output_dir, step_name="upload prebuilts to CAS")
        else:
            api.cipd_util.upload_package(
                pkg_name=props.cipd_pkg_name,
                pkg_root=output_dir,
                search_tag={"git_revision": revision},
            )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    properties = api.properties(
        InputProperties(
            project="third_party/prebuilts",
            manifest="third_party/prebuilts",
            remote="https://fuchsia.googlesource.com/manifest",
            packing_script="generate.sh",
            cipd_pkg_name="fuchsia/third_party/foo",
            content_manifest="contents.json",
        )
    )

    yield api.buildbucket_util.test("try", tryjob=True) + properties
    yield api.buildbucket_util.test("ci") + properties
