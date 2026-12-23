# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building and publishing CIPD prebuilts."""

from __future__ import annotations

import string
from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.recipes.fuchsia.publish_build_artifacts import InputProperties

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    cas_util as cas_util_module,
    checkout as checkout_module,
    cipd_util as cipd_util_module,
    gsutil as gsutil_module,
    raw_result as raw_result_module,
    sso as sso_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    file as file_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    build: build_module.API
    buildbucket: buildbucket_module.API
    cas_util: cas_util_module.API
    checkout: checkout_module.API
    cipd_util: cipd_util_module.API
    file: file_module.API
    gsutil: gsutil_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    sso: sso_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
        attributes=props.checkout_attributes,
    )

    build_results = api.build.with_options(
        checkout=checkout,
        fint_params_path=props.fint_params_path,
        use_sandboxing=props.enable_build_sandboxing,
    )
    assert build_results is not None

    cas_digests = {}

    for tool in props.tools:
        with api.step.nest(f"resolve tool: {tool.name}"):
            path = build_results.tool(tool.name, os=tool.os)
            if tool.cipd_package:
                assert tool.cipd_package.endswith("/${platform}"), (
                    f"package {tool.cipd_package} must have a ${{platform}} suffix"
                )

        publish_artifact(
            api,
            props.publish,
            tool.name,
            path,
            checkout.root_dir,
            props.remote,
            cas_digests,
            tool.cipd_package,
            tool.gcs_bucket,
            tool.gcs_path,
        )

    if props.package_archive_cipd_path:
        cipd_path_tmpl = string.Template(props.package_archive_cipd_path)

        # Compute effective CIPD destinations and ensuring no collisions.
        cipd_dest_to_package = {}
        for archive_path, package_props in build_results.package_archives:
            cipd_dest = cipd_path_tmpl.substitute(package_props)
            assert cipd_dest not in cipd_dest_to_package, (
                f"packages {cipd_dest_to_package[cipd_dest]} and {(archive_path, package_props)!r} resolve to the same cipd dest: {cipd_dest}"
            )
            cipd_dest_to_package[cipd_dest] = (archive_path, package_props)

        # Upload each package.
        for cipd_dest, package in cipd_dest_to_package.items():
            archive_path, package_props = package
            publish_artifact(
                api,
                props.publish,
                package_props["name"],
                archive_path,
                checkout.root_dir,
                props.remote,
                cas_digests,
                cipd_dest,
            )

    if props.root_build_artifacts_cipd_path:
        # Compute effective CIPD destination for each file and ensuring no collisions.
        cipd_dest_to_file = {}
        for file in build_results.exported_files:
            filename = file["name"]
            filepath = file["path"]
            cipd_dest = props.root_build_artifacts_cipd_path + "/" + filename
            assert cipd_dest not in cipd_dest_to_file, (
                f"packages {cipd_dest_to_file[cipd_dest]} and {(filename, filepath)!r} resolve to the same cipd dest: {cipd_dest}"
            )
            cipd_dest_to_file[cipd_dest] = (filename, filepath)

        # Upload each file.
        for cipd_dest, (filename, filepath) in cipd_dest_to_file.items():
            publish_artifact(
                api,
                props.publish,
                filename,
                filepath,
                checkout.root_dir,
                props.remote,
                cas_digests,
                cipd_dest,
            )

    if not props.publish:
        with api.step.nest("set cas_digests output property") as presentation:
            presentation.properties["cas_digests"] = cas_digests


def publish_artifact(
    api: DEPS,
    publish: bool,
    name: str,
    path: config_types.Path,
    checkout_root: config_types.Path,
    remote: str,
    cas_digests: dict[str, str],
    cipd_pkg: str | None = None,
    gcs_bucket: str | None = None,
    gcs_path: str | None = None,
) -> None:
    with api.step.nest(f"publish artifact: {name}"):
        maybe_upload_cipd(
            api,
            publish,
            name,
            path,
            checkout_root,
            remote,
            cas_digests,
            cipd_pkg,
        )

        maybe_upload_gcs(
            api,
            publish,
            name,
            path,
            cas_digests,
            gcs_bucket,
            gcs_path,
        )


def with_package_metadata(
    api: DEPS,
    name: str,
    path: config_types.Path,
    checkout_root: config_types.Path,
    remote: str,
) -> config_types.Path:
    pkg_root = api.path.mkdtemp(name)
    api.file.copy(
        name=f"copy {name} to build artifact directory",
        source=path,
        dest=pkg_root,
    )

    # Some packages published by this recipe end up being rolled back into the
    # Fuchsia checkout, where the license validation rules require a LICENSE
    # file and README.fuchsia file in every CIPD package.
    api.file.copy(
        name="add LICENSE file to build artifact directory",
        source=checkout_root / "LICENSE",
        dest=pkg_root,
    )
    api.file.write_text(
        name="add README.fuchsia file to build artifact directory",
        dest=pkg_root / "README.fuchsia",
        text_data=f"""\
Name: {name}
URL: {api.sso.sso_to_https(remote)}
License File: LICENSE
""",
        include_log=True,
    )
    return pkg_root


def maybe_upload_cipd(
    api: DEPS,
    publish: bool,
    name: str,
    path: config_types.Path,
    checkout_root: config_types.Path,
    remote: str,
    cas_digests: dict[str, str],
    cipd_pkg: str | None,
) -> None:
    if not cipd_pkg:
        return

    pkg_root = with_package_metadata(api, name, path, checkout_root, remote)

    if not publish:
        cas_digest = api.cas_util.upload(pkg_root)
        cas_digests[cipd_pkg] = cas_digest
        return

    revision = str(api.buildbucket.build.input.gitiles_commit.id)
    api.cipd_util.upload_package(
        cipd_pkg,
        pkg_root=pkg_root,
        search_tag={"git_revision": revision},
        repository=remote,
        install_mode=None,
    )


def maybe_upload_gcs(
    api: DEPS,
    publish: bool,
    name: str,
    path: config_types.Path,
    cas_digests: dict[str, str],
    gcs_bucket: str | None,
    gcs_path: str | None,
) -> None:
    assert bool(gcs_bucket) == bool(gcs_path), (
        f"{name}: both gcs_bucket and gcs_path need to be specified, or neither."
    )

    if not gcs_bucket or not gcs_path:
        return

    if not publish:
        cas_digest = api.cas_util.upload(path)
        cas_digests[f"gs://{gcs_bucket}/{gcs_path}"] = cas_digest
        return

    api.gsutil.upload(
        src=path,
        bucket=gcs_bucket,
        dst=gcs_path,
        link_name=name,
        name=f"upload {name} to {gcs_bucket}",
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def test(name: str, tryjob: bool = False) -> recipe_test_api.TestData:
        repo = "https://fuchsia.googlesource.com/integration"
        properties = InputProperties(
            publish=not tryjob,
            manifest="flower",
            remote=repo,
            fint_params_path="host-prebuilts.textproto",
            checkout_attributes=["foo-package"],
            enable_build_sandboxing=True,
            tools=[
                InputProperties.Tool(name="foo", cipd_package="tools/foo/${platform}"),
                InputProperties.Tool(
                    name="bar",
                    os="win",
                    cipd_package="tools/bar/${platform}",
                    gcs_bucket="bkt",
                    gcs_path="bar",
                ),
                InputProperties.Tool(
                    name="baz",
                    gcs_bucket="bkt",
                    gcs_path="baz",
                ),
            ],
            package_archive_cipd_path="base/package-${name}/cpu-${cpu}/api-${api_level}",
            root_build_artifacts_cipd_path="base/files",
        )
        ret = api.test(name) + api.properties(properties)
        if tryjob:
            ret += api.buildbucket.try_build(git_repo=repo)
        else:
            ret += api.buildbucket.ci_build(git_repo=repo)
        return ret

    yield test("ci")

    yield test("cq", tryjob=True)
