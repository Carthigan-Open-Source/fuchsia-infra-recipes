# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for generating docs for uploading Fuchsia.dev."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.docsgen import InputProperties

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    git as git_module,
    git_checkout as git_checkout_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    archive as archive_module,
    buildbucket as buildbucket_module,
    context as context_module,
    file as file_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    archive: archive_module.API
    build: build_module.API
    buildbucket: buildbucket_module.API
    checkout: checkout_module.API
    context: context_module.API
    file: file_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    properties: properties_module.TEST_API


REFERENCE_DOCS_REPOSITORY = "https://fuchsia.googlesource.com/reference-docs"
REFERENCE_DOCS_PROJECT = "reference-docs"

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
        use_incremental_cache=props.incremental_build,
    )

    build_results = api.build.with_options(
        checkout=checkout,
        fint_params_path=props.fint_params_path,
        incremental=props.incremental_build,
    )
    assert build_results is not None

    with api.step.nest("checkout reference-docs"):
        reference_docs_dir, _ = api.git_checkout(REFERENCE_DOCS_REPOSITORY)

    gen_docs_dict = api.file.read_json(
        "read generated_docs.json", build_results.build_dir / "generated_docs.json"
    )
    for doc_params in gen_docs_dict:
        with api.step.nest(doc_params["name"]):
            gen_doc(
                api,
                build_results.build_dir,
                doc_params,
                reference_docs_dir,
                api.buildbucket.build.input.gitiles_commit.ref,
            )

    with api.context(cwd=reference_docs_dir):
        if props.dry_run:
            api.step.empty("dry run - skipping git push")
        else:
            api.git.push(refs=["HEAD:main"])


def gen_doc(
    api: DEPS,
    build_dir: config_types.Path,
    doc_params: Mapping[str, Any],
    reference_docs_dir: config_types.Path,
    branch_name: str,
) -> None:
    """Copy output reference documentation to reference docs repo.

    This is the generic function to copy output reference documentation to
    reference docs repo. Reference documentation is generated from tools/docsgen
    and may or may not be archived. This function decompresses the output if
    needed and attempts to check in any differences via git. Reference doc also
    takes into account the branch of the generated doc by placing the docs into
    the appropriate branch folder.

    Args:
        build_dir (Path): Path to build directory from build_with_options step.
        doc_params (dict): Dictionary of relevant paths for reference doc.
        reference_docs_dir (Path): Path to reference docs root directory.
        branch_name (str): Name of branch.
    """
    doc_name = doc_params["name"]
    out_dir = api.path.mkdtemp(doc_name)
    branch_name = branch_name.split("/")[-1]

    if "archive" in doc_params:
        out_dir = out_dir / "archive"
        arch_path = build_dir / doc_params["archive"]["origin_file"]
        api.path.mock_add_paths(arch_path)
        if not api.path.exists(arch_path):
            return  # pragma: no cover

        # Decompress file to get all ref docs and handle base folder if exists
        api.archive.extract(f"decompress {doc_name}", arch_path, out_dir)
        if "base_folder" in doc_params["archive"]:
            output_path = out_dir / doc_params["archive"]["base_folder"]
        else:
            output_path = out_dir
    else:
        for origin_file in doc_params["origin_files"]:
            basename = api.path.basename(origin_file)
            api.file.copy(
                name=f"copy {origin_file}",
                source=build_dir / origin_file,
                dest=out_dir / basename,
            )
        output_path = out_dir

    reference_docs_outdir = reference_docs_dir.joinpath(
        branch_name, doc_params["dest_folder"]
    )
    # Clear the prior ref docs and move results in.
    api.file.rmtree(
        name=f"clear reference-docs/{branch_name}/{doc_params['dest_folder']}",
        source=reference_docs_outdir,
    )
    api.file.move(
        name=f"move {doc_name} to reference-docs/{branch_name}/{doc_params['dest_folder']}",
        source=output_path,
        dest=reference_docs_outdir,
    )
    with api.context(cwd=reference_docs_dir):
        # Add all modified files to git cache.
        api.git.add(add_all=True)
        # Only commit and push if there's a diff, otherwise commit fails.
        commit_message = f"[{doc_name}] Update reference docs for {branch_name}"
        if api.git.diff(ref_base="", cached=True, exit_code=True, ok_ret="any").retcode:
            api.git.commit(commit_message)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        props = {
            "remote": "https://fuchsia.googlesource.com/integration",
            "fint_params_path": "docsgen.textproto",
            "manifest": "flower",
        }
        props.update(kwargs)
        return api.properties(InputProperties(**props))

    json_contents = [
        {
            "name": "driversdoc",
            "origin_files": ["all_drivers_doc.json"],
            "dest_folder": "sdk/drivers",
        },
        {
            "name": "clidoc",
            "archive": {
                "origin_file": "host_x64/obj/tools/docsgen/clidoc_out.tar.gz",
                "base_folder": "clidoc",
            },
            "dest_folder": "sdk/tools/clidoc",
        },
        {
            "name": "clidoc2",
            "archive": {
                "origin_file": "host_x64/obj/tools/docsgen/clidoc_out.tar.gz",
            },
            "dest_folder": "sdk/tools/clidoc2",
        },
    ]

    yield (
        api.buildbucket_util.test("main")
        + properties()
        + api.step_data("read generated_docs.json", api.file.read_json(json_contents))
        + api.step_data("driversdoc.git diff", retcode=1)
    )

    yield (
        api.buildbucket_util.test("dryrun")
        + properties(dry_run=True)
        + api.step_data("read generated_docs.json", api.file.read_json(json_contents))
        + api.step_data("driversdoc.git diff", retcode=1)
    )
