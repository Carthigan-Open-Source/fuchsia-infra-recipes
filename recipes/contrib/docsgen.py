# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for generating docs for uploading Fuchsia.dev."""

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/build",
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/git",
    "recipe_engine/archive",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]

GENERATORS = ["dartdoc"]

REFERENCE_DOCS_REPOSITORY = "https://fuchsia.googlesource.com/reference-docs"
API_DOCS_RESOURCES_REPOSITORY = "https://fuchsia.googlesource.com/api-docs-resources"

DARTDOC_COMMIT_MESSAGE = "[dartdoc] Update dart reference docs"

PROPERTIES = {
    "dry_run": Property(
        kind=bool, help="Whether to upload docs to firebase.", default=False
    ),
    # TODO(olivernewman): Convert to protobuf properties and make a Generator
    # enum.
    "generators": Property(
        kind=List(str), help="Packages to build", default=GENERATORS
    ),
    "manifest": Property(kind=str, help="Jiri manifest to use", default="topaz/topaz"),
    "output_name": Property(
        kind=str,
        help="Name of top-level output reference-docs directory",
        default="all",
    ),
    "remote": Property(
        kind=str,
        help="Remote manifest repository",
        default="https://fuchsia.googlesource.com/integration",
    ),
    "fint_params_path": Property(kind=str, help="Path to a fint params file"),
}


def RunSteps(api, dry_run, generators, manifest, output_name, remote, fint_params_path):

    checkout = api.checkout.fuchsia_with_options(manifest=manifest, remote=remote)
    build_results = api.build.with_options(
        checkout=checkout, fint_params_path=fint_params_path
    )

    if "dartdoc" in generators:
        with api.step.nest("dartdoc"):
            gen_dartdoc(
                api,
                build_results.build_dir,
                output_name,
                dry_run,
            )


def gen_dartdoc(api, build_dir, output_name, dry_run):
    """Generate dartdoc output.

    Dartdoc is generated from tools/docsgen in BUILD and is zipped. This
    function unzips the file and attempts to check in any differences
    via git.

    Args:
        build_dir (Path): Path to the dartdoc_zip.
        output_name (str): Output name of the directory.
        dry_run (str): Run but don't push.
    """
    gen_docs_dict = api.file.read_json(
        "read generated_docs.json", build_dir.join("generated_docs.json")
    )
    dartdoc_out = build_dir.join(gen_docs_dict["output_path"])
    dartdoc_zip_path = dartdoc_out.join(gen_docs_dict["dartdoc_zip"])
    dart_output = dartdoc_out.join("out_tmp")

    api.path.mock_add_paths(dartdoc_zip_path)
    if not api.path.exists(dartdoc_zip_path):
        return  # pragma: no cover

    # Unzip the zip file to get all dartdocs
    api.archive.extract(
        "unzip dartdoc zip", dartdoc_zip_path, dart_output, archive_type="zip"
    )

    # Markdown docs are committed to reference docs repo. Checkout the repo here
    # to minimize the likelihood of a race with another bot trying to commit to
    # the same repo between this bot's checkout and commit.
    reference_docs_dir = api.path["start_dir"].join("reference-docs")
    with api.step.nest("checkout reference-docs"):
        api.git.checkout(REFERENCE_DOCS_REPOSITORY, path=reference_docs_dir)

        reference_docs_dart_dir = reference_docs_dir.join(output_name, "dart")
        # Clear the prior dart docs and move results in.
        api.file.rmtree(
            name="clear reference-docs/out/dart",
            source=reference_docs_dart_dir,
        )
        api.file.move(
            name="move docs to reference-docs/out/dart",
            source=dart_output.join("docs"),
            dest=reference_docs_dart_dir,
        )
    with api.context(cwd=reference_docs_dir):
        # Add all modified files to git cache.
        api.git.add(add_all=True)
        # Only commit and push if there's a diff, otherwise commit fails.
        if api.git.diff(
            ref_base=None, cached=True, exit_code=True, ok_ret="any"
        ).retcode:
            api.git.commit(DARTDOC_COMMIT_MESSAGE)
            if not dry_run:
                api.git.push(refs=["HEAD:main"])


def GenTests(api):
    yield (
        api.buildbucket_util.test("docsgen")
        + api.properties(fint_params_path="docsgen.textproto")
        + api.step_data(
            "dartdoc.read generated_docs.json",
            api.file.read_json({"output_path": "fake_path", "dartdoc_zip": ""}),
        )
        + api.step_data("dartdoc.git diff", retcode=1)
    )
