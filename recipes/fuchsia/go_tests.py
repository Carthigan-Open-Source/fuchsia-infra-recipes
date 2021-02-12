# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""A recipe for testing Go code in a Fuchsia checkout using standard Go tooling.

We use `go test` instead of the Fuchsia build/test system to ensure that Go
code in Fuchsia is compatible with standard Go tooling. Maintaining this
compatibility has several advantages:
- Enables useful text editor integration with Go tools (autocomplete,
  intellisense, linting, etc.).
- Using `go test` is much faster than doing a full fx build and test cycle,
  significantly speeding up iteration.
- Makes it easier for new contributors familiar with standard Go tooling to
  get up to speed writing Go in Fuchsia.
"""


from PB.recipes.fuchsia.fuchsia.go_tests import InputProperties

DEPS = [
    "fuchsia/build_input_resolver",
    "fuchsia/checkout",
    "fuchsia/status_check",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/step",
]

PROPERTIES = InputProperties

# Go files that are marked as NOT satisfying this build constraint will be
# excluded from testing, since some Fuchsia Go code is incompatible with the
# native Go toolchain. See https://golang.org/cmd/go/#hdr-Build_constraints for
# more info on build tags.
FILTER_TAG = "build_with_native_toolchain"


def RunSteps(api, props):
    api.build_input_resolver.resolve(
        default_project_url="https://fuchsia.googlesource.com/fuchsia"
    )
    checkout = api.checkout.fuchsia_with_options(
        path=api.path["start_dir"].join("fuchsia"),
        manifest=props.manifest,
        remote=props.remote,
    )

    platform = "%s-%s" % (
        api.platform.name.replace("win", "windows"),
        {"intel": "x64", "arm": "arm64"}[api.platform.arch],
    )
    go_exe = checkout.root_dir.join(
        "prebuilt", "third_party", "go", platform, "bin", "go"
    )
    api.path.mock_add_paths(go_exe)
    if not api.path.exists(go_exe):  # pragma: no cover
        raise api.step.InfraFailure(
            "go executable does not exist at expected path: %s" % go_exe
        )

    go_mod_files = api.file.glob_paths(
        "find go package dirs",
        source=checkout.root_dir,
        pattern="*/go.mod",
        test_data=["src/go.mod", "tools/go.mod"],
    )
    with api.step.defer_results():
        for go_mod in go_mod_files:
            pkg_dir = api.path.abs_to_path(api.path.dirname(go_mod))
            dirname = api.path.relpath(pkg_dir, start=checkout.root_dir)
            with api.context(cwd=pkg_dir):
                # Use -short for now to help with getting the builder green for
                # fxbug.dev/58804. The tests requiring a fx build should call
                # t.Skip() when testing.Short() is true.
                cmd = [go_exe, "test", "-v", "-short", "-tags", FILTER_TAG, "./..."]
                api.step("go test -short //%s" % dirname, cmd)


def GenTests(api):
    yield api.status_check.test("basic")
