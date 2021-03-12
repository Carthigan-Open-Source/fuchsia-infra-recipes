# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for checks that require a checkout but not a full build."""

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/build",
    "fuchsia/checkout",
    "fuchsia/git",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = {
    "manifest": Property(kind=str, help="Jiri manifest to use. Should include //topaz"),
    "remote": Property(kind=str, help="Remote manifest repository"),
    "check_licenses_configs": Property(
        kind=List(str),
        help="Config file paths to pass to check-licenses, relative to checkout root",
        default=(),
    ),
    "fint_params_path": Property(kind=str, help="Spec path to pass to fint"),
    "fint_build": Property(
        kind=bool, help="Whether to build using fint instead of Ninja", default=False
    ),
}


def RunSteps(
    api, remote, manifest, check_licenses_configs, fint_params_path, fint_build
):
    checkout_root = api.path["start_dir"].join("fuchsia")
    checkout = api.checkout.fuchsia_with_options(
        path=checkout_root, manifest=manifest, remote=remote,
    )

    build_results = api.build.with_options(
        checkout=checkout,
        fint_params_path=fint_params_path,
        build_images=False,
        tools=["doc-checker", "check-licenses"],
        fint_build=fint_build,
    )

    with api.context(cwd=checkout.root_dir):
        api.step("doc_check", [build_results.tool("doc-checker"), "--local-links-only"])

        # Check gn formatting. Doesn't attempt to suggest fixes, the tricium recipe
        # does that.
        with api.step.nest("gn format"):
            # On try jobs, only check the modified files. On CI, check them all.
            if (
                api.buildbucket.build.input
                and api.buildbucket.build.input.gerrit_changes
            ):
                files = checkout.changed_files(
                    api.buildbucket.build.input,
                    test_data=["bar/BUILD.gn", "foo.cc", "third_party/foo/BUILD.gn",],
                    deleted=False,
                )
            else:
                step_result = api.git.ls_files(
                    step_name="get gn files",
                    file="*.gn*",
                    test_data="bar/BUILD.gn\nfoo.cc\nthird_party/foo/BUILD.gn",
                )
                files = step_result.stdout.strip("\n").split("\n")
            files = [
                f
                for f in files
                if f.endswith((".gn", ".gni")) and "third_party" not in f
            ]
            if files:
                api.step(
                    "gn format --dry-run",
                    [build_results.tool("gn"), "format", "--dry-run"] + files,
                )

        check_licenses_command = [
            build_results.tool("check-licenses"),
            "-output_license_file=false",
        ]
        if check_licenses_configs:
            check_licenses_command.append(
                "-config_file=%s" % ",".join(check_licenses_configs)
            )
        api.step("check-licenses", check_licenses_command)


def GenTests(api):
    def props(**kwargs):
        return api.properties(
            manifest="fuchsia",
            remote="https://fuchsia.googlesource.com/manifest",
            fint_params_path="specs/static-checks.textproto",
            **kwargs
        )

    yield (
        api.status_check.test("default_ci")
        + api.buildbucket.ci_build(git_repo="https://fuchsia.googlesource.com/fuchsia")
        + props(check_licenses_configs=["config1.json", "config2.json"])
    )
    yield (
        api.status_check.test("default_cq")
        + api.buildbucket.try_build(git_repo="https://fuchsia.googlesource.com/fuchsia")
        + props()
    )
