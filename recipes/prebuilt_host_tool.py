# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building and publishing CIPD prebuilts."""

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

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

PROPERTIES = {
    "manifest": Property(kind=str, help="Jiri manifest to use"),
    "remote": Property(kind=str, help="Remote manifest repository"),
    "ninja_targets": Property(
        kind=List(basestring), help="Extra targets to pass to ninja", default=()
    ),
    "fint_params_path": Property(
        kind=str, help="A path within the checkout to a fint parameters file"
    ),
    "exclude_images": Property(kind=bool, help="Don't build images"),
    "fint_build": Property(
        kind=bool, help="Whether to build using fint instead of Ninja", default=False
    ),
    "cipd_pkg_prefix": Property(
        kind=str,
        help="The CIPD prefix where the tool binaries should be uploaded",
        default=None,
    ),
}


def RunSteps(
    api,
    manifest,
    remote,
    ninja_targets,
    fint_params_path,
    exclude_images,
    fint_build,
    cipd_pkg_prefix,
):
    checkout = api.checkout.fuchsia_with_options(
        path=api.path["start_dir"], manifest=manifest, remote=remote
    )

    build_results = api.build.with_options(
        checkout=checkout,
        ninja_targets=ninja_targets,
        build_images=not exclude_images,
        fint_params_path=fint_params_path,
        fint_build=fint_build,
    )

    if not api.buildbucket_util.is_tryjob:
        revision = str(api.buildbucket.build.input.gitiles_commit.id)
        assert revision
        for ninja_target in ninja_targets:
            tool_path = build_results.build_dir.join(*ninja_target.split("/"))
            package_name = "%s/%s/${platform}" % (
                cipd_pkg_prefix,
                api.path.basename(tool_path),
            )
            api.upload.cipd_package(
                package_name,
                api.path.abs_to_path(api.path.dirname(tool_path)),
                [api.upload.FilePath(tool_path)],
                {"git_revision": revision},
                repository=remote,
                install_mode=None,
            )


def GenTests(api):
    def test(name, **prop_kwargs):
        repo = "https://fuchsia.googlesource.com/integration"
        properties = dict(
            cipd_pkg_prefix="fuchsia/tools",
            manifest="flower",
            ninja_targets=["host_x64/foo"],
            remote=repo,
            fint_params_path="host-prebuilts.textproto",
            exclude_images=True,
        )
        properties.update(prop_kwargs)
        return (
            api.status_check.test(name)
            + api.buildbucket.ci_build(git_repo=repo)
            + api.properties(**properties)
        )

    yield test("default")
