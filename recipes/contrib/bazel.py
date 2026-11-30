# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Bazel."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest
from PB.recipes.fuchsia.contrib.bazel import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cipd_util as cipd_util_module,
    git as git_module,
    git_checkout as git_checkout_module,
    platform_util as platform_util_module,
    raw_result as raw_result_module,
    uploader_util as uploader_util_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    proto as proto_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    cipd: cipd_module.API
    cipd_util: cipd_util_module.API
    context: context_module.API
    file: file_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    path: path_module.API
    platform_util: platform_util_module.API
    proto: proto_module.API
    raw_io: raw_io_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    uploader_util: uploader_util_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    cipd: cipd_module.TEST_API
    file: file_module.TEST_API
    git: git_module.TEST_API
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


PROPERTIES = InputProperties

CIPD_SERVER_HOST = "chrome-infra-packages.appspot.com"

# Building Bazel from sources requires a previous version of
# Bazel to create a distribution archive. These constants provide
# the path and version of the corresponding CIPD package.
#
# This version was used to build the following Bazel sources successfully:
#
# - Bazel 8.5.1  (itself)
# - Bazel 8.6.0
# - Bazel 8.8.0
# - Bazel 9.2.0
#
BAZEL_BOOT_CIPD_PATH = "fuchsia/third_party/3pp/bazel"
BAZEL_BOOT_CIPD_VERSION = "version:2@8.5.1.8"

# The JDK package to use for building Bazel.
JDK_CIPD_PATH = "chromium/third_party/jdk"
JDK_CIPD_VERSION = "version:2@jdk-21.0.5+11.8fb6cd615f.cr4"

# Where to get the Bazel sources from, and the default branch to checkout when
# neither a Buildbucket input nor `ref` property specifies one.
BAZEL_GIT_URL = (
    "https://fuchsia.googlesource.com/third_party/github.com/bazelbuild/bazel"
)
DEFAULT_BAZEL_VERSION = "8.9.0"
DEFAULT_BAZEL_GIT_BRANCH = f"refs/heads/upstream/release-{DEFAULT_BAZEL_VERSION}"
RELEASE_TAG_RE = re.compile(r"^\d+\.\d+\.\d+$")


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    host_platform = api.platform_util.host
    if not host_platform.is_linux:
        raise api.step.StepFailure("Only Linux is supported")
    if host_platform.platform not in ("linux-amd64"):
        raise api.step.StepFailure(  # pragma: no cover
            f"Unsupported platform {host_platform.platform}: only linux-amd64 is supported"
        )
    if props.platform and props.platform != host_platform.platform:
        raise api.step.StepFailure(
            f"Cross-compilation is not supported (host: {host_platform.platform}, target: {props.platform})"
        )

    target_platform = host_platform

    default_ref = props.ref or DEFAULT_BAZEL_GIT_BRANCH
    build_input = api.buildbucket.build.input
    gerrit_change = (
        build_input.gerrit_changes[0] if build_input.gerrit_changes else None
    )
    gitiles_commit = build_input.gitiles_commit
    ref: str | None
    if (
        gerrit_change
        and f"https://{gerrit_change.host.replace('-review', '')}/{gerrit_change.project}"
        == BAZEL_GIT_URL
    ):
        # Resolved lazily in resolve_bazel_version() only if needed, avoiding a
        # duplicate Gerrit RPC on the common path.
        ref = None
    elif (
        gitiles_commit.project
        and f"https://{gitiles_commit.host}/{gitiles_commit.project}" == BAZEL_GIT_URL
    ):
        ref = gitiles_commit.ref
    else:
        ref = default_ref

    manifest = Manifest()
    src_dir, initial_revision = api.git_checkout(
        BAZEL_GIT_URL,
        fallback_ref=default_ref,
    )

    # NOTE: A 3pp recipe downloads prebuilt binaries from official Bazel mirrors and
    # copies them into a CIPD archive at fuchsia/third_party/3pp/bazel.
    #
    # The current recipe uploads its artifacts at fuchsia/third_party/bazel instead.
    # This will allow removing the 3pp recipe in the future when all Fuchsia checkouts
    # use the path below to download their prebuilt Bazel version.
    package_name = f"fuchsia/third_party/bazel/{target_platform}"
    upload_pkg = props.upload_to_cipd
    # git_checkout leaves src_dir on a detached HEAD without populating refs/heads/*.
    result = api.uploader_util.prepare_checkout(
        pkg_name=package_name,
        checkout_dir=src_dir,
        current_revision=initial_revision,
        ref="HEAD",
        min_baking_delay_days=props.min_baking_delay_days,
        force_build=props.force_build,
        upload_package=upload_pkg,
    )
    if not result.should_build:
        return
    revision = result.commit
    was_rewound = revision != initial_revision
    git_checkout = manifest.directories[str(src_dir)].git_checkout
    git_checkout.repo_url = BAZEL_GIT_URL
    git_checkout.revision = revision

    bazel_version = resolve_bazel_version(
        api,
        src_dir,
        ref,
        prefer_ref_over_module_bazel=not was_rewound,
    )
    api.step.empty("bazel version", step_text=bazel_version)

    with api.step.nest("ensure packages"), api.context(infra_steps=True):
        cipd_dir = api.path.start_dir / "cipd"
        pkgs = api.cipd.EnsureFile()

        # Ensure the Fuchsia toolchain and Linux sysroot are used to build C++ binaries.
        pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
        pkgs.add_package(
            "fuchsia/third_party/sysroot/linux",
            "integration",
            "sysroot",
        )
        pkgs.add_package(
            BAZEL_BOOT_CIPD_PATH + "/${platform}",
            BAZEL_BOOT_CIPD_VERSION,
            "boot_bazel",
        )
        pkgs.add_package(
            JDK_CIPD_PATH,
            JDK_CIPD_VERSION,
            "jdk",
        )
        ensured = api.cipd.ensure(cipd_dir, pkgs)
        for subdir, pins in ensured.items():
            directory = manifest.directories[str(cipd_dir / subdir)]
            directory.cipd_server_host = CIPD_SERVER_HOST
            for pin in pins:
                directory.cipd_package[pin.package].instance_id = pin.instance_id

    staging_dir = api.path.mkdtemp("bazel")
    build_dir = staging_dir / "build"
    api.file.ensure_directory("create build dir", build_dir)
    install_dir = staging_dir / "install"
    api.file.ensure_directory("create install dir", install_dir)

    boot_bazel = props.boot_bazel or (cipd_dir.joinpath("boot_bazel", "bazel"))

    build_script = api.resource("build-bazel.sh")
    cmd = [
        build_script,
        f"--install-dir={install_dir}",
        f"--bazel-src-dir={src_dir}",
        f"--bazel-version={bazel_version}",
        f"--build-dir={build_dir}",
        f"--clang-bindir={cipd_dir.joinpath('bin')}",
        f"--sysroot-dir={cipd_dir.joinpath('sysroot')}",
        f"--boot-bazel={boot_bazel}",
        f"--java-home={cipd_dir.joinpath('jdk')}",
    ]

    with api.context(env_prefixes={"PATH": [build_script.parent]}):
        api.step("build bazel", cmd)

    api.file.write_proto(
        "source manifest",
        install_dir / "source_manifest.json",
        manifest,
        api.proto.JSONPB,
    )

    if props.upload_to_cipd:
        # Upload the installation to CIPD for production builds.
        # Note: upload_package updates the default "latest" CIPD ref, which may
        # move across branches or to prereleases when building multiple refs.
        # This is benign in practice because Fuchsia checkouts pin Bazel by
        # version/git_revision tag and never select it via the "latest" ref.
        api.cipd_util.upload_package(
            package_name,
            install_dir,
            search_tag={"git_revision": revision},
            tags={"version": bazel_version},
            repository=BAZEL_GIT_URL,
            metadata=[("version", bazel_version)],
        )


def version_from_ref(ref: str) -> str | None:
    """Extract a Bazel version from a release branch or tag ref."""
    for prefix in ("refs/heads/upstream/release-", "refs/tags/"):
        if ref.startswith(prefix):
            version = ref.removeprefix(prefix)
            if version and "/" not in version:
                return version
    return None


def resolve_bazel_version(
    api: DEPS,
    src_dir: config_types.Path,
    ref: str | None,
    *,
    prefer_ref_over_module_bazel: bool,
) -> str:
    """Resolve the Bazel version for the checked-out HEAD commit.

    Upstream Bazel frequently omits bumping MODULE.bazel on patch releases
    (e.g. refs/tags/9.3.3 still declares 9.3.2), so exact tags on HEAD take
    precedence, followed by the release branch/tag ref when HEAD was not
    rewound by a baking delay, and finally MODULE.bazel (e.g. for main or
    rewound untagged ancestors).
    """
    with api.context(cwd=src_dir):
        tags_stdout = api.git(
            "list tags at HEAD",
            "tag",
            "--points-at",
            "HEAD",
            stdout=api.raw_io.output_text(add_output_log=True),
            step_test_data=lambda: api.raw_io.test_api.stream_output_text(""),
        ).stdout
    tags = [
        tag
        for line in tags_stdout.splitlines()
        if (tag := line.strip()) and "/" not in tag
    ]
    if tags:
        release_tags = sorted(t for t in tags if RELEASE_TAG_RE.match(t))
        return release_tags[0] if release_tags else sorted(tags)[0]

    if prefer_ref_over_module_bazel and ref:
        ref_version = version_from_ref(ref)
        if ref_version:
            return ref_version

    module_bazel = api.file.read_text(
        "read bazel version",
        src_dir / "MODULE.bazel",
        test_data=f'module(\n    name = "bazel",\n    version = "{DEFAULT_BAZEL_VERSION}",\n)\n',
    )
    try:
        tree = ast.parse(module_bazel)
    except SyntaxError:
        tree = None
    if tree:
        for node in tree.body:
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "module"
            ):
                for kw in node.value.keywords:
                    if (
                        kw.arg == "version"
                        and isinstance(kw.value, ast.Constant)
                        and isinstance(kw.value.value, str)
                        and kw.value.value
                    ):
                        return kw.value.value

    if ref is None:
        ref = api.buildbucket_util.triggering_ref or ""

    ref_version = version_from_ref(ref)
    if ref_version:
        return ref_version

    raise api.step.StepFailure(
        f"Could not determine Bazel version from tags, MODULE.bazel, or ref {ref!r}"
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.buildbucket_util.test(
            "linux-amd64",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
    )

    yield (
        api.buildbucket_util.test(
            "try_linux-amd64",
            bucket="try",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
            tryjob=True,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
    )

    yield (
        api.buildbucket_util.test(
            "with_boot_bazel_override",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(InputProperties(boot_bazel="/path/to/custom/bazel"))
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_up_to_date",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(InputProperties(min_baking_delay_days=14, upload_to_cipd=True))
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.step_data(
            f"prepare uploader checkout.check package up-to-date.cipd search fuchsia/third_party/bazel/linux-amd64 git_revision:{'b' * 40}",
            api.cipd.example_search("fuchsia/third_party/bazel/linux-amd64"),
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.check package up-to-date",
        )
        + api.post_process(post_process.DoesNotRun, "build bazel")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_build_needed",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(InputProperties(min_baking_delay_days=14, upload_to_cipd=True))
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.checkout baked commit",
        )
        + api.post_process(post_process.MustRun, "build bazel")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_immature_repo",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(InputProperties(min_baking_delay_days=14))
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "",
            retcode=128,
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.no baked commit found; waiting for repository to mature",
        )
        + api.post_process(post_process.DoesNotRun, "build bazel")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_force_build",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(InputProperties(min_baking_delay_days=14, force_build=True))
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.checkout baked commit",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "prepare uploader checkout.check package up-to-date",
        )
        + api.post_process(post_process.MustRun, "build bazel")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_tryjob",
            bucket="try",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
            tryjob=True,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(InputProperties(min_baking_delay_days=14))
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.checkout baked commit",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "prepare uploader checkout.check package up-to-date",
        )
        + api.post_process(post_process.MustRun, "build bazel")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "unsupported_mac",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
            status="FAILURE",
        )
        + api.platform.name("mac")
        + api.post_process(post_process.StatusFailure)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "unsupported_cross",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
            status="FAILURE",
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(InputProperties(platform="linux-arm64"))
        + api.post_process(post_process.StatusFailure)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "head_tag_takes_precedence",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            git_ref="refs/heads/upstream/release-9.3.3",
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.step_data(
            "list tags at HEAD",
            stdout=api.raw_io.output_text("9.3.3rc1\n9.3.3\nreleases/9.3.3\n"),
        )
        + api.post_process(post_process.DoesNotRun, "read bazel version")
        + api.post_process(
            post_process.StepCommandContains,
            "build bazel",
            ["--bazel-version=9.3.3"],
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "head_rc_tag",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            git_ref="refs/heads/main",
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.step_data(
            "list tags at HEAD",
            stdout=api.raw_io.output_text("9.3.3rc1\n"),
        )
        + api.post_process(post_process.DoesNotRun, "read bazel version")
        + api.post_process(
            post_process.StepCommandContains,
            "build bazel",
            ["--bazel-version=9.3.3rc1"],
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "release_branch_beats_stale_module_bazel",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            git_ref="refs/heads/upstream/release-9.3.3",
            revision="",
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch",
            ["upstream/release-9.3.3"],
        )
        + api.post_process(post_process.DoesNotRun, "read bazel version")
        + api.post_process(
            post_process.StepCommandContains,
            "build bazel",
            ["--bazel-version=9.3.3"],
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "ref_property_baked_rewind_uses_module_bazel",
            bucket="prod",
            generic=True,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(
            InputProperties(
                ref="refs/heads/upstream/release-9.2.0",
                min_baking_delay_days=14,
                upload_to_cipd=True,
            )
        )
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.step_data(
            "read bazel version",
            api.file.read_text(
                'module(\n    name = "bazel",\n    version = "9.1.0",\n)\n'
            ),
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch",
            ["upstream/release-9.2.0"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "prepare uploader checkout.get baked commit.git log",
            ["HEAD"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "build bazel",
            ["--bazel-version=9.1.0"],
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "ref_property_main_reads_module_bazel",
            bucket="prod",
            generic=True,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(InputProperties(ref="refs/heads/main"))
        + api.step_data(
            "read bazel version",
            api.file.read_text(
                'module(name = "bazel", version = "10.0.0-prerelease")\n'
                'bazel_dep(name = "platforms", version = "0.0.10")\n'
            ),
        )
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch",
            ["main"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "build bazel",
            ["--bazel-version=10.0.0-prerelease"],
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "try_bazel_version_from_target_branch",
            bucket="try",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
            tryjob=True,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.buildbucket_util.tryjob_branch("upstream/release-9.2.0")
        + api.step_data(
            "read bazel version",
            api.file.read_text(
                'module(name = "bazel")\n'
                'bazel_dep(name = "platforms", version = "0.0.10")\n'
            ),
        )
        + api.post_process(
            post_process.StepCommandContains,
            "build bazel",
            ["--bazel-version=9.2.0"],
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "syntax_error_module_bazel_fallback",
            bucket="try",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
            tryjob=True,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.buildbucket_util.tryjob_branch("upstream/release-9.2.0")
        + api.step_data(
            "read bazel version",
            api.file.read_text("async = 1\n"),
        )
        + api.post_process(
            post_process.StepCommandContains,
            "build bazel",
            ["--bazel-version=9.2.0"],
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "nested_tag_missing_version_failure",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            git_ref="refs/tags/releases/9.2.0",
            revision="a" * 40,
            status="FAILURE",
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.step_data(
            "read bazel version",
            api.file.read_text('module(name = "bazel")\n'),
        )
        + api.post_process(post_process.StatusFailure)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "gitiles_id_only_missing_version_failure",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            git_ref="",
            revision="a" * 40,
            status="FAILURE",
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.step_data(
            "read bazel version",
            api.file.read_text('module(name = "bazel")\n'),
        )
        + api.post_process(post_process.StatusFailure)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "manual_default_branch",
            bucket="prod",
            generic=True,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.post_process(
            post_process.StepCommandContains,
            "checkout.git fetch",
            [f"upstream/release-{DEFAULT_BAZEL_VERSION}"],
        )
        + api.post_process(post_process.DoesNotRun, "read bazel version")
        + api.post_process(
            post_process.StepCommandContains,
            "build bazel",
            [f"--bazel-version={DEFAULT_BAZEL_VERSION}"],
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )
