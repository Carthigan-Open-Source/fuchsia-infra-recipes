# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Go toolchain."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.go_toolchain import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cipd_util as cipd_util_module,
    git_checkout as git_checkout_module,
    go as go_module,
    macos_sdk as macos_sdk_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd: cipd_module.API
    cipd_util: cipd_util_module.API
    context: context_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    go: go_module.API
    macos_sdk: macos_sdk_module.API
    path: path_module.API
    platform: platform_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

# Files and directories to clean up before and after a build, mirroring what go
# itself does for a release.
# See https://github.com/golang/build/blob/6c34d49dff4864185cb351d06518ce3a76efb6a2/cmd/release/release.go#L240:L248
PREBUILD_CLEAN_FILES = [
    ".gitattributes",
    ".gitignore",
    ".hgignore",
    ".hgtags",
    "misc/dashboard",
    "misc/makerelease",
]
PREBUILD_CLEAN_DIRS = [
    ".git",
    ".github",
]
# See https://github.com/golang/build/blob/6c34d49dff4864185cb351d06518ce3a76efb6a2/cmd/release/release.go#L464:L467
POSTBUILD_CLEAN_FILES = [
    "VERSION.cache",
]
POSTBUILD_CLEAN_DIRS = [
    "pkg/bootstrap",
    "pkg/obj",
]

FUCHSIA_THIRD_PARTY_GO_REPO = "https://fuchsia.googlesource.com/third_party/go"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    host_platform = api.cipd_util.platform_name
    target_platform = props.platform or host_platform

    go_dir, revision = api.git_checkout(repo=FUCHSIA_THIRD_PARTY_GO_REPO)

    with api.step.nest("ensure_packages"), api.context(infra_steps=True):
        cipd_dir = api.path.start_dir / "cipd"
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package(
            "fuchsia/third_party/clang/${platform}",
            "integration",
        )
        api.cipd.ensure(cipd_dir, pkgs)

    # Create a symlink for `ar` on PATH. Despite Go accepting the environment
    # variable `AR`, it appears some code paths hardcode `ar` and do PATH
    # lookups and do not find `llvm-ar`.
    tool_symlink_dir = api.path.mkdtemp()
    if not api.platform.is_win:
        with api.step.nest("create tool symlinks"):
            for tool in ["ar"]:
                api.file.symlink(
                    f"create {tool}".format(tool),
                    cipd_dir.joinpath("bin", f"llvm-{tool}".format(tool)),
                    tool_symlink_dir / tool,
                )

    cipd_os, cipd_cpu = target_platform.split("-")
    goos = cipd_os.replace("mac", "darwin")
    goarch = cipd_cpu.replace("armv6", "arm")

    # Set CGO_ENABLED=0 as it is not necessary for builds of the Go toolchain
    # post-1.20 and we do not have `gcc` installed for it to find. However,
    # some tests appear to ignore CGO_ENABLED=0 and attempt to run compiles
    # with a cgo toolchain, so feed it `CC` and `AR` to make those happy. Also
    # see additional comments about `ar` above.
    env = {
        "AR": cipd_dir.joinpath("bin", "llvm-ar"),
        "CC": cipd_dir.joinpath("bin", "clang"),
        "CGO_ENABLED": 0,
        "GOOS": goos,
        "GOARCH": goarch,
        "GOROOT_BOOTSTRAP": api.go.go_root,
    }

    with (
        api.macos_sdk(),
        api.context(
            cwd=go_dir / "src",
            env=env,
            env_prefixes={"PATH": [cipd_dir / "bin", tool_symlink_dir]},
        ),
    ):
        with api.step.nest("pre-build file removal"):
            for filename in PREBUILD_CLEAN_FILES:
                api.file.remove(filename, go_dir / filename)
            for dirname in PREBUILD_CLEAN_DIRS:
                api.file.rmtree(dirname, go_dir / dirname)

        api.step("build", [go_dir.joinpath("src", "make.bash")])

        if host_platform == target_platform:
            with api.context(env_prefixes={"PATH": [go_dir / "bin"]}):
                api.step(
                    "test",
                    [
                        go_dir.joinpath("src", "run.bash"),
                    ],
                )

    # Remove after testing, as some tests may rely on the contents.
    with api.step.nest("post-build file removal"):
        for filename in POSTBUILD_CLEAN_FILES:
            api.file.remove(filename, go_dir / filename)
        for dirname in POSTBUILD_CLEAN_DIRS:
            api.file.rmtree(dirname, go_dir / dirname)

    # Some builders cross-compile (e.g. linux-arm64 is built on x64 machines),
    # in which case make.bash leaves the host binaries in bin/ and writes the
    # target binaries to bin/{GOOS}_{GOARCH}/. Move all of the target binaries
    # into bin/ so that everything in the package runs on the target platform.
    if host_platform != target_platform:
        cross_bin_dir = go_dir.joinpath("bin", f"{goos}_{goarch}")
        with api.step.nest(f"post-build {target_platform} modifications"):
            ext = ".exe" if goos == "windows" else ""
            expected = {f"go{ext}", f"gofmt{ext}"}
            entries = api.file.listdir(
                "list cross-compiled binaries",
                cross_bin_dir,
                test_data=sorted(expected),
            )
            names = [api.path.basename(entry) for entry in entries]
            assert expected.issubset(names), (
                f"unexpected contents of bin/{goos}_{goarch}: {names}"
            )
            for name in names:
                api.file.move(
                    f"move {name} to bin/", cross_bin_dir / name, go_dir / "bin" / name
                )
            api.file.rmtree(f"remove bin/{goos}_{goarch}/", cross_bin_dir)

    if props.dry_run:
        api.step.empty("Dry run: Skipping CIPD package upload")
        return

    go_version = (
        api.file.read_text(
            "read go version", go_dir / "VERSION", test_data="go1.8\nblah"
        )
        .strip()
        # The VERSION file may contain multiple lines, only the first line
        # should be considered as the version.
        .splitlines()[0]
    )
    assert go_version, "Cannot determine Go version"

    api.cipd_util.upload_package(
        "fuchsia/go/" + target_platform,
        go_dir,
        search_tag={"git_revision": revision},
        repository=FUCHSIA_THIRD_PARTY_GO_REPO,
        metadata=[("version", go_version)],
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    properties = {
        "checkout.project": "integration",
        "checkout.manifest": "third_party/go",
        "checkout.remote": "https://fuchsia.googlesource.com/third_party/go",
    }
    amd64 = {
        "platform": "linux-amd64",
    }
    arm64 = {
        "platform": "linux-arm64",
    }
    win_amd64 = {
        "platform": "windows-amd64",
    }

    yield (
        api.buildbucket_util.test("cq-amd64", tryjob=True)
        + api.properties(**properties, dry_run=True)
        + api.properties(**amd64)
    )

    yield (
        api.buildbucket_util.test("ci-amd64")
        + api.properties(**properties, dry_run=True)
        + api.properties(**amd64)
    )

    yield (
        api.buildbucket_util.test("cq-arm64", tryjob=True)
        + api.properties(**properties, dry_run=True)
        + api.properties(**arm64)
    )

    yield (
        api.buildbucket_util.test("prod-amd64")
        + api.properties(**properties, dry_run=False)
        + api.properties(**amd64)
    )

    yield (
        api.buildbucket_util.test("prod-arm64")
        + api.properties(**properties, dry_run=False)
        + api.properties(**arm64)
    )

    yield (
        api.buildbucket_util.test("prod-win-amd64")
        + api.properties(**properties, dry_run=False)
        + api.properties(**win_amd64)
    )
