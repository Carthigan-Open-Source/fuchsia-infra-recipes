# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for updating CIPD refs based on the contents of Fuchsia integration."""

from PB.recipes.fuchsia.cipd_integration_tagger import InputProperties
from recipe_engine import post_process, recipe_api

DEPS = [
    "fuchsia/checkout",
    "fuchsia/jiri",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


def RunSteps(
    api: recipe_api.RecipeScriptApi,
    props: InputProperties,
):
    props.ref = props.ref or "integration"

    # TODO(nmulcahey): Get the manifest structure without checkout out all of
    # Fuchsia. Jiri doesn't currently expose this as an explicit option, it
    # may be possible to do it by running int + import + using remote
    # manifests. But at least the packages and run-hooks can be skipped.
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
        fetch_packages=False,
    )

    with api.context(cwd=checkout.root_dir):
        package_data = api.jiri.package(props.packages)

        for package in package_data:
            platforms = package.get("platforms", None)
            if not platforms:
                set_ref(
                    api=api,
                    name=package["name"],
                    version=package["version"],
                    ref=props.ref,
                    dry_run=props.dry_run,
                )
                continue

            for platform in platforms:
                set_ref(
                    api=api,
                    name=package["name"].replace("${platform}", platform),
                    version=package["version"],
                    ref=props.ref,
                    dry_run=props.dry_run,
                )


def set_ref(
    api: recipe_api.RecipeScriptApi,
    name: str,
    version: str,
    ref: str,
    dry_run: bool,
):
    with api.step.nest(name) as pres:
        instance = api.cipd.describe(name, version)
        for entry in instance.refs:
            if entry.ref == ref:
                api.step.empty("already set")
                return

        if dry_run:
            with api.step.nest(f"cipd set-ref {name}"):
                api.step.empty(f"{version} {ref}")
            pres.step_summary_text = "dry-run"
        else:
            api.cipd.set_ref(
                package_name=name,
                version=version,
                refs=[ref],
            )


def GenTests(api):
    version = "0123456789ABCDEF"
    version_1 = "0123456789ABCDEF,1"
    unset_version = "DEADBEAF"

    def package_test_data():
        data = [
            {
                "name": "ref-set/${platform}",
                "platforms": ["linux-x64", "mac-x64"],
                "version": version,
            },
            {
                "name": "ref-set/linux-arm64",
                "version": version_1,
            },
            {
                "name": "ref-unset/${platform}",
                "platforms": ["linux-x64"],
                "version": unset_version,
            },
        ]
        return api.jiri.package(data)

    def properties(**kwargs):
        props = {
            "packages": ["ref-set/${platform}", "ref-unset/${platform}"],
            "remote": "https://fuchsia.googlesource.com/integration",
            "manifest": "flower",
        }
        props.update(kwargs)
        return api.properties(**props)

    def cipd_describe(package: str, ref: str):
        return api.step_data(
            f"{package}.cipd describe {package}",
            api.cipd.example_describe(
                package,
                version,
                test_data_refs=(ref,),
            ),
        )

    def set_ref(
        package: str,
        version: str,
        ref: str = "integration",
        dry_run: bool = False,
    ):
        step_name = f"{package}.cipd set-ref {package}"
        res = api.post_process(post_process.MustRun, step_name)
        if dry_run:
            res += api.post_process(
                post_process.MustRun, f"{step_name}.{version} {ref}"
            )
        else:
            res += api.post_process(
                post_process.StepCommandContains,
                step_name,
                ("-version", version),
            )
            res += api.post_process(
                post_process.StepCommandContains,
                step_name,
                ("-ref", ref),
            )
        return res

    def already_set(package: str):
        res = api.post_process(post_process.MustRun, package)
        res += api.post_process(
            post_process.DoesNotRun,
            f"{package}.cipd set-ref {package}",
        )
        res += api.post_process(
            post_process.MustRun,
            f"{package}.already set",
        )
        return res

    yield (
        api.test("default")
        + properties()
        + api.step_data("jiri package", package_test_data())
        + api.post_process(post_process.DropExpectation, "checkout")
        + set_ref("ref-set/linux-x64", version)
        + set_ref("ref-set/mac-x64", version)
        + set_ref("ref-set/linux-arm64", version_1)
        + set_ref("ref-unset/linux-x64", unset_version)
    )

    yield (
        api.test("dry_run")
        + properties(dry_run=True)
        + api.step_data("jiri package", package_test_data())
        + api.post_process(post_process.DropExpectation, "checkout")
        + set_ref("ref-set/linux-x64", version, dry_run=True)
        + set_ref("ref-set/mac-x64", version, dry_run=True)
        + set_ref("ref-set/linux-arm64", version_1, dry_run=True)
        + set_ref("ref-unset/linux-x64", unset_version, dry_run=True)
    )

    yield (
        api.test("already_set")
        + properties()
        + api.step_data("jiri package", package_test_data())
        + api.post_process(post_process.DropExpectation, "checkout")
        + cipd_describe("ref-set/linux-x64", "integration")
        + already_set("ref-set/linux-x64")
        + set_ref("ref-set/mac-x64", version)
        + cipd_describe("ref-set/linux-arm64", "integration")
        + already_set("ref-set/linux-arm64")
        + set_ref("ref-unset/linux-x64", unset_version)
    )
