# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Bloaty."""

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/build_input_resolver",
    "fuchsia/checkout",
    "fuchsia/git",
    "fuchsia/gitiles",
    "fuchsia/go",
    "fuchsia/goma",
    "fuchsia/upload",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = {
    "repository": Property(
        kind=str,
        help="Git repository URL",
        default="https://fuchsia.googlesource.com/third_party/bloaty",
    ),
    "revision": Property(kind=str, help="Revision", default=None),
    "platform": Property(kind=str, help="CIPD target platform", default=None),
}

PLATFORM_TO_TRIPLE = {
    "linux-amd64": "x86_64-linux-gnu",
    "linux-arm64": "aarch64-linux-gnu",
    "mac-amd64": "x86_64-apple-darwin",
}
PLATFORMS = PLATFORM_TO_TRIPLE.keys()


def platform_sysroot(api, cipd_dir, platform):
    if platform.startswith("linux"):
        return cipd_dir.join("sysroot")
    elif platform.startswith("mac"):  # pragma: no cover
        # TODO(IN-148): Eventually use our own hermetic sysroot as for Linux.
        step_result = api.step(
            "xcrun",
            ["xcrun", "--sdk", "macosx", "--show-sdk-path"],
            stdout=api.raw_io.output(name="sdk-path", add_output_log=True),
            step_test_data=lambda: api.raw_io.test_api.stream_output(
                "/some/xcode/path"
            ),
        )
        return step_result.stdout.strip()
    assert False, "unsupported platform"  # pragma: no cover
    return None  # pragma: no cover


def cmake(api, cipd_dir, src_dir, platform, step_name="cmake"):
    platform_sysroot(api, cipd_dir, platform)
    if platform.startswith("linux"):
        options = (
            "-DCMAKE_LINKER=%s" % cipd_dir.join("bin", "ld.lld"),
            "-DCMAKE_NM=%s" % cipd_dir.join("bin", "llvm-nm"),
            "-DCMAKE_OBJCOPY=%s" % cipd_dir.join("bin", "llvm-objcopy"),
            "-DCMAKE_OBJDUMP=%s" % cipd_dir.join("bin", "llvm-objdump"),
            "-DCMAKE_RANLIB=%s" % cipd_dir.join("bin", "llvm-ranlib"),
            "-DCMAKE_STRIP=%s" % cipd_dir.join("bin", "llvm-strip"),
            "-DCMAKE_EXE_LINKER_FLAGS=-static-libstdc++ -ldl -lpthread",
        )
    else:
        options = ()

    target = PLATFORM_TO_TRIPLE[platform]
    return api.step(
        step_name,
        [
            cipd_dir.join("bin", "cmake"),
            "-GNinja",
            "-DCMAKE_BUILD_TYPE=Release",
            "-DCMAKE_MAKE_PROGRAM=%s" % cipd_dir.join("ninja"),
            "-DCMAKE_C_COMPILER_LAUNCHER=%s" % api.goma.goma_dir.join("gomacc"),
            "-DCMAKE_C_COMPILER=%s" % cipd_dir.join("bin", "clang"),
            "-DCMAKE_C_COMPILER_TARGET=%s" % target,
            "-DCMAKE_CXX_COMPILER_LAUNCHER=%s" % api.goma.goma_dir.join("gomacc"),
            "-DCMAKE_CXX_COMPILER=%s" % cipd_dir.join("bin", "clang++"),
            "-DCMAKE_CXX_COMPILER_TARGET=%s" % target,
            "-DRUST_TOOLCHAIN_PREFIX=%s" % cipd_dir.join("bin"),
        ]
        + list(options)
        + [src_dir],
    )


def RunSteps(api, repository, revision, platform):
    api.build_input_resolver.resolve(
        default_project_url="https://fuchsia.googlesource.com/third_party/bloaty"
    )

    api.goma.ensure()

    # TODO: factor this out into a host_build recipe module.
    host_platform = "%s-%s" % (
        api.platform.name.replace("win", "windows"),
        {"intel": {32: "386", 64: "amd64",}, "arm": {32: "armv6", 64: "arm64",},}[
            api.platform.arch
        ][api.platform.bits],
    )
    target_platform = platform or host_platform

    src_dir = api.path["start_dir"].join("bloaty_src")
    with api.step.nest("checkout"), api.context(infra_steps=True):
        build_input = api.buildbucket.build.input
        if build_input.gerrit_changes:
            revision = api.git.checkout_cl(
                build_input.gerrit_changes[0], path=src_dir, rebase_merges=True
            )
        else:
            revision = api.git.checkout_commit(build_input.gitiles_commit, path=src_dir)

    build_dir = api.path["start_dir"].join("bloaty_build")
    api.file.ensure_directory("ensure build dir", build_dir)

    cipd_dir = api.path["start_dir"].join("cipd")
    with api.step.nest("ensure_packages"), api.context(infra_steps=True):
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("infra/cmake/${platform}", "version:3.9.2")
        pkgs.add_package("infra/ninja/${platform}", "version:1.8.2")
        pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
        pkgs.add_package("fuchsia/rust/${platform}", "latest")
        if target_platform.startswith("linux"):
            pkgs.add_package(
                "fuchsia/sysroot/%s" % target_platform, "latest", "sysroot"
            )
        api.cipd.ensure(cipd_dir, pkgs)

    with api.goma.build_with_goma():
        env = {"RUSTC": cipd_dir.join("bin", "rustc")}
        with api.context(cwd=build_dir, env=env):
            cmake(api, cipd_dir, src_dir, target_platform)
            api.step("build", [cipd_dir.join("ninja"), "-j%d" % api.goma.jobs])
            api.step("test", [cipd_dir.join("ninja"), "test"])

    if not api.buildbucket_util.is_tryjob:
        api.upload.cipd_package(
            pkg_name="fuchsia/third_party/bloaty/" + target_platform,
            pkg_root=build_dir,
            pkg_paths=[api.upload.FilePath(build_dir.join("bloaty"))],
            search_tag={"git_revision": revision},
            repository=repository,
        )


def GenTests(api):
    for platform in ["linux", "mac"]:
        yield (
            api.test(platform + "_ci_success")
            + api.buildbucket.ci_build(
                git_repo="https://fuchsia.googlesource.com/third_party/bloaty",
                revision="deadbeef",
            )
            + api.platform.name(platform)
            + api.properties(platform=platform + "-amd64")
            + api.step_data(
                "cipd.cipd search fuchsia/third_party/bloaty/"
                + platform
                + "-amd64 "
                + "git_revision:deadbeef",
                api.cipd.example_search(
                    "fuchsia/third_party/bloaty/" + platform + "-amd64 ", []
                ),
            )
        )
        yield (
            api.test(platform + "_try_success")
            + api.buildbucket.try_build(
                project="bloaty",
                git_repo="https://fuchsia.googlesource.com/third_party/bloaty",
            )
            + api.gitiles.refs("refs", ["refs/heads/fuchsia", "deadbeef",])
            + api.build_input_resolver.set_gerrit_branch("fuchsia")
            + api.platform.name(platform)
            + api.properties(platform=platform + "-amd64")
        )
