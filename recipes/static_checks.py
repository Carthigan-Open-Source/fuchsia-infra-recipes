# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for checks that require a checkout but not a full build."""

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/build",
    "fuchsia/checkout",
    "fuchsia/git",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = {
    "manifest": Property(kind=str, help="Jiri manifest to use. Should include //topaz"),
    "remote": Property(kind=str, help="Remote manifest repository"),
}


def RunSteps(api, remote, manifest):
    checkout_root = api.path["start_dir"].join("fuchsia")
    checkout = api.checkout.fuchsia_with_options(
        path=checkout_root,
        build=api.buildbucket.build,
        manifest=manifest,
        remote=remote,
    )
    fuchsia_build_dir = checkout.root_dir.join("out", "default")

    # Check docs.
    doc_checker_output_path = "dart-tools/doc-checker"
    with api.step.nest("build"):
        gn_results = api.build.gen(
            checkout_root=checkout.root_dir,
            fuchsia_build_dir=fuchsia_build_dir,
            # Target doesn't matter since it's a host-side target
            target="x64",
            build_type="debug",
            packages=["//tools/doc_checker"],
            # Product doesn't matter; bringup.gni is faster that core.gni
            product="products/bringup.gni",
        )

        api.build.ninja(
            gn_results=gn_results,
            targets=[doc_checker_output_path],
            # Skip building zircon since it is unnecessary
            build_zircon=False,
        )
    doc_checker_path = fuchsia_build_dir.join(doc_checker_output_path)
    with api.context(cwd=checkout.root_dir):
        api.step("doc_check", [doc_checker_path, "--local-links-only"])

    # Check gn formatting. Doesn't attempt to suggest fixes, the tricium recipe
    # does that.
    with api.step.nest("gn format"):
        # On try jobs, only check the modified files. On CI, check them all.
        if api.buildbucket.build.input and api.buildbucket.build.input.gerrit_changes:
            # Call manually instead of using api.git.get_changed_files() to use
            # --diff-filter=d to exclude deleted files, because we don't want to
            # check those.
            step_result = api.git(
                "diff-tree",
                "--no-commit-id",
                "--name-only",
                "--diff-filter=d",
                "-r",
                "-z",
                "HEAD",
                name="get changed files",
                step_test_data=lambda: api.raw_io.test_api.stream_output(
                    "BUILD.gn\0foo.cc\0"
                ),
                stdout=api.raw_io.output(),
            )
        else:
            step_result = api.git(
                "ls-files",
                "-z",
                "--",
                "*.gn*",
                name="get gn files",
                stdout=api.raw_io.output(),
                step_test_data=lambda: api.raw_io.test_api.stream_output(
                    "BUILD.gn\0foo.cc\0"
                ),
            )
        files = [
            f
            for f in step_result.stdout.strip("\0").split("\0")
            if f.endswith((".gn", ".gni"))
        ]
        api.step(
            "gn format --dry-run",
            [gn_results.tool("gn"), "format", "--dry-run"] + files,
        )


def GenTests(api):
    yield (
        api.test("default_ci")
        + api.buildbucket.ci_build(git_repo="https://fuchsia.googlesource.com/fuchsia")
        + api.properties(
            manifest="fuchsia", remote="https://fuchsia.googlesource.com/manifest",
        )
    )
    yield (
        api.test("default_cq")
        + api.buildbucket.try_build(git_repo="https://fuchsia.googlesource.com/fuchsia")
        + api.properties(
            manifest="fuchsia", remote="https://fuchsia.googlesource.com/manifest",
        )
    )
