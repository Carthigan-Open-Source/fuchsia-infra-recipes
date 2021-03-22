# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building and publishing CIPD prebuilts."""

from PB.recipes.fuchsia.prebuilt_host_tool import InputProps

DEPS = [
    "fuchsia/build",
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/status_check",
    "fuchsia/upload",
    "recipe_engine/buildbucket",
    "recipe_engine/path",
    "recipe_engine/properties",
]

PROPERTIES = InputProps


def RunSteps(api, props):
    checkout = api.checkout.fuchsia_with_options(
        path=api.path["start_dir"], manifest=props.manifest, remote=props.remote
    )

    build_results = api.build.with_options(
        checkout=checkout,
        ninja_targets=props.ninja_targets,
        build_images=not props.exclude_images,
        fint_params_path=props.fint_params_path,
        fint_build=props.fint_build,
    )

    if not api.buildbucket_util.is_tryjob:
        revision = str(api.buildbucket.build.input.gitiles_commit.id)
        assert revision
        for ninja_target in props.ninja_targets:
            tool_path = build_results.build_dir.join(*ninja_target.split("/"))
            package_name = "%s/%s/${platform}" % (
                props.cipd_pkg_prefix,
                api.path.basename(tool_path),
            )
            api.upload.cipd_package(
                package_name,
                api.path.abs_to_path(api.path.dirname(tool_path)),
                [api.upload.FilePath(tool_path)],
                {"git_revision": revision},
                repository=props.remote,
                install_mode=None,
            )


def GenTests(api):
    def test(name):
        repo = "https://fuchsia.googlesource.com/integration"
        properties = InputProps(
            manifest="flower",
            remote=repo,
            ninja_targets=["host_x64/foo"],
            fint_params_path="host-prebuilts.textproto",
            exclude_images=True,
            cipd_pkg_prefix="fuchsia/tools",
        )
        return (
            api.status_check.test(name)
            + api.buildbucket.ci_build(git_repo=repo)
            + api.properties(properties)
        )

    yield test("default")
