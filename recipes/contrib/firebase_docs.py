# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for generating docs for upload to Firebase."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.firebase_docs import InputProperties

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    checkout as checkout_module,
    git_checkout as git_checkout_module,
    python3 as python3_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.build.api import FuchsiaBuildResults
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    build: build_module.API
    cas_util: cas_util_module.API
    checkout: checkout_module.API
    cipd: cipd_module.API
    context: context_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    path: path_module.API
    python3: python3_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API


GENERATORS = ["clang-doc", "rustdoc"]

REFERENCE_DOCS_REPOSITORY = "https://fuchsia.googlesource.com/reference-docs"
API_DOCS_RESOURCES_REPOSITORY = "https://fuchsia.googlesource.com/api-docs-resources"

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    if not props.generators:
        props.generators.extend(GENERATORS)

    cipd_dir = api.path.start_dir / "cipd"
    node_modules_dir = cipd_dir / "node_modules"
    with api.step.nest("ensure_packages"), api.context(infra_steps=True):
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("infra/nodejs/nodejs/${platform}", "latest")
        api.cipd.ensure(cipd_dir, pkgs)

        # firebase-tools expects to live in the node_modules subdir of where nodejs is installed.
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("infra/npm/firebase-tools", "latest")
        api.cipd.ensure(node_modules_dir, pkgs)

    with api.step.nest("checkout api docs"):
        resources_dir, _ = api.git_checkout(API_DOCS_RESOURCES_REPOSITORY)

    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest, remote=props.remote
    )

    build_results = api.build.with_options(
        checkout=checkout,
        fint_params_path=props.fint_params_path,
        timeout_secs=props.build_timeout_secs or 90 * 60,
    )
    assert build_results is not None

    docs_dir = checkout.root_dir / "firebase"

    api.file.rmtree("remove old docs", docs_dir)
    api.file.copytree("copy resources", resources_dir, docs_dir)

    if "clang-doc" in props.generators:
        with api.step.nest("clang-doc"):
            gen_clang_doc(api, docs_dir, build_results)
    if "rustdoc" in props.generators:
        with api.step.nest("rustdoc"):
            gen_rustdoc(api, checkout.root_dir, docs_dir, build_results)

    # Only deploy if running the default 'all' one, to avoid deploying partial docs to firebase.

    upload_to_prod = not props.dry_run and props.output_name == "all"
    if upload_to_prod:
        with api.context(cwd=docs_dir, env={"PATH": str(cipd_dir / "bin")}):
            api.step(
                "firebase deploy",
                [
                    node_modules_dir.joinpath(".bin", "firebase"),
                    "deploy",
                    "--only",
                    "hosting",
                    "--debug",
                ],
            )
    else:
        # upload to cas so that we have visibility and don't break go/rvos-rustdoc
        step_name = "upload docs to cas instead of firebase"
        api.cas_util.upload(docs_dir, step_name=step_name)


def gen_rustdoc(
    api: DEPS,
    checkout_root: config_types.Path,
    docs_dir: config_types.Path,
    build_results: FuchsiaBuildResults,
) -> None:
    """Generate rust output.

    The rustdoc script runs on GN targets.

    Args:
        checkout_root (Path): root fuchsia checkout dir
        docs_dir (Path): The output directory for documentation.
        build_results (Path): from api.build.with_options
    """

    rustdoc_link_output_base = api.path.mkdtemp("rustdoc_link_output_base")

    with api.context(
        cwd=build_results.build_dir,
        env={
            "FUCHSIA_DIR": api.path.relpath(checkout_root, build_results.build_dir),
            # We call all scripts with the build dir as the working directory.
            # With '.' as the FUCHSIA_BUILD_DIR, we can ensure calls to
            # Path(x).relative_to(FUCHSIA_BUILD_DIR) from the script are
            # no-ops.
            "FUCHSIA_BUILD_DIR": api.path.relpath(
                build_results.build_dir, build_results.build_dir
            ),
        },
    ):
        fx_rustdoc_link = build_results.tool("rustdoc-link")
        rebased_rustdoc_link_output_base = api.path.relpath(
            rustdoc_link_output_base, build_results.build_dir
        )
        api.python3(
            "run fx rustdoc-link --dry-run to generate a documentation plan",
            [
                fx_rustdoc_link,
                "--dry-run",  # generate actions.json
                "--no-build",  # we already ran api.build.with_options
                "--verbose",  # make debugging failures easier
                "--output-base",
                rebased_rustdoc_link_output_base,
            ],
        )

    # See the `fx rustdoc-link --help` text for a description
    # of the contents of the docs/rust/actions.json file.
    rustdoc_actions = api.file.read_json(
        "read the documentation plan that fx rustdoc-link --dry-run generated",
        rustdoc_link_output_base.joinpath("actions.json"),
        test_data={
            "host_action": {
                "build_action": None,
                "rustdoc_action": {"argfile": "docs/rust/argfiles/host.args"},
                "copy_action": {
                    "srcs": [
                        "host_x64/gen/build/rust/tests/rustdoc-link/basic-dry-run/bar.aux.doc/.",
                        "host_x64/gen/build/rust/tests/rustdoc-link/basic-dry-run/baz.aux.doc/.",
                    ],
                    "dst": "some/temp/dir/docs/rust/doc/host",
                },
            },
            "fuchsia_action": {
                "build_action": None,
                "rustdoc_action": {"argfile": "docs/rust/argfiles/fuchsia.args"},
                "copy_action": {
                    "srcs": [
                        "gen/build/rust/tests/rustdoc-link/basic-dry-run/foo.aux.doc/."
                    ],
                    "dst": "some/temp/dir/docs/rust/doc",
                },
            },
            "zip_action": None,
            "verify_action": {
                "executable": "path/to/vendored/python3",
                "args": [
                    "../../path/to/rustdoc_link_verify.py",
                    "some/temp/dir/docs/rust/doc",
                ],
            },
        },
    )

    # We are going to ignore "zip_action" and "build_action" in the above file.
    # They are probably None. It also wouldn't make sense to execute them in the context
    # of this infra recipe.

    with api.step.nest("build host docs"):
        execute_target_action(
            api=api,
            target_action=rustdoc_actions["host_action"],
            build_results=build_results,
        )

    with api.step.nest("build fuchsia docs"):
        execute_target_action(
            api=api,
            target_action=rustdoc_actions["fuchsia_action"],
            build_results=build_results,
        )

    with api.context(
        cwd=build_results.build_dir,
        env={
            "FUCHSIA_DIR": str(checkout_root),
            "FUCHSIA_BUILD_DIR": str(build_results.build_dir),
        },
    ):
        # verify script exits with nonzero return code if it determines that
        # docs are broken
        api.step(
            "run verify script to ensure Rust docs are not empty or trivially broken",
            [
                rustdoc_actions["verify_action"]["executable"],
                *rustdoc_actions["verify_action"]["args"],
            ],
        )

    publish_destination_dir = docs_dir.joinpath("public", "rust")
    api.file.move(
        "move intermediate docs to publish destination",
        rustdoc_link_output_base.joinpath("doc"),
        publish_destination_dir,
    )


def execute_target_action(
    api: DEPS, target_action: Mapping[str, Any], build_results: FuchsiaBuildResults
) -> None:
    """Merges docs for a particular target (host or fuchsia) into build_dir/docs/rust/doc."""

    rustdoc_executable = build_results.tool("rustdoc")
    argfile = "@" + target_action["rustdoc_action"]["argfile"]
    with api.context(cwd=build_results.build_dir):
        try:
            api.step("run rustdoc --merge=finalize", [rustdoc_executable, argfile])
        except api.step.StepFailure:
            pass
    with api.step.nest("copy docs to intermediate destination"):
        srcs = target_action["copy_action"]["srcs"]
        dst = build_results.build_dir.joinpath(target_action["copy_action"]["dst"])
        for src in srcs:
            name = f"copy {src}"
            # Do not use joinpath. We would like to keep trailing slash dots in src.
            src = f"{build_results.build_dir}/{src}"
            try:
                copytree_dirs_exist_ok(api, name, src, dst)
            except api.step.StepFailure:
                pass


def copytree_dirs_exist_ok(
    api: DEPS, name: str, src: str, dst: config_types.Path
) -> None:
    """Behaves like shutil.copytree(src, dst, dirs_exist_ok=True).

    api.file.copytree doesn't yet support this option
    """
    api.step(
        name,
        [
            "cp",
            "--recursive",
            "--force",
            src,
            dst,
        ],
    )


def gen_clang_doc(
    api: DEPS, docs_dir: config_types.Path, build_results: FuchsiaBuildResults
) -> None:
    """Generate clang-doc output.

    clang-doc runs on the translation units specified in the compilation database
    file. This file will be generated by gn_results after filtering unwanted
    directories or files. clang-doc will output documentation files directly in
    docs_dir.

    Args:
        docs_dir (Path): The output directory for documentation.
        build_results (FuchsiaBuildResults): Result of a fuchsia build.
    """
    clang_doc_output = api.path.start_dir / "clang-doc"
    with api.context(cwd=build_results.checkout.root_dir):
        api.step(
            "run clang-doc",
            [
                build_results.tool("clang-doc"),
                "--executor=all-TUs",
                "--output",
                clang_doc_output,
                "--public",
                "--filter=(.*fuchsia.(sdk|src|zircon).*)",
                "--format=html",
                "--base=cpp",
                build_results.compdb_path,
            ],
        )

    # clang-doc creates an 'html' subfolder in the output directory, so move it
    # to the correct location for firebase to publish.
    api.file.move(
        "move clang-doc html to destination",
        clang_doc_output.joinpath("html"),
        docs_dir.joinpath("public", "cpp"),
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(dry_run: bool) -> recipe_test_api.TestData:
        return api.properties(
            InputProperties(
                dry_run=dry_run,
                remote="https://fuchsia.googlesource.com/integration",
                fint_params_path="specs/firebase-docs.textproto",
                manifest="flower",
                output_name="all",
            )
        )

    yield (api.buildbucket_util.test("firebase_docs") + properties(dry_run=False))
    yield (
        api.buildbucket_util.test("firebase_docs_dry_run") + properties(dry_run=True)
    )
    # need to mock failures so that we cover `pass` statements
    fail_to_exec_rustdoc = "rustdoc.build fuchsia docs.run rustdoc --merge=finalize"
    fail_to_merge = "rustdoc.build host docs.copy docs to intermediate destination.copy host_x64/gen/build/rust/tests/rustdoc-link/basic-dry-run/bar.aux.doc/."
    yield (
        api.buildbucket_util.test("firebase_docs_failing_rustdoc")
        + properties(dry_run=False)
        + api.step_data(fail_to_merge, retcode=1)
        + api.step_data(fail_to_exec_rustdoc, retcode=1)
    )
