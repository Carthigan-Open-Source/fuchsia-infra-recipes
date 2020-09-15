# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for automatically updating Flutter and Dart."""

from collections import OrderedDict

import re

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/buildbucket_util",
    "fuchsia/dart_util",
    "fuchsia/debug_symbols",
    "fuchsia/gerrit",
    "fuchsia/git",
    "fuchsia/gitiles",
    "fuchsia/jiri",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = {
    "manifest": Property(kind=str, help="Jiri manifest to use", default="topaz/topaz"),
    "remote": Property(
        kind=str,
        help="Remote manifest repository",
        default="https://fuchsia.googlesource.com/integration",
    ),
    "flutter_manifest": Property(
        kind=str, help="Jiri manifest for flutter", default="topaz/flutter"
    ),
    "dart_manifest": Property(
        kind=str, help="Jiri manifest for dart", default="topaz/dart"
    ),
    "dart_third_party_pkg_manifest": Property(
        kind=str,
        help="Jiri manifest for dart_third_party_pkg",
        default="topaz/dart_third_party_pkg",
    ),
    "revision": Property(kind=str, help="flutter/flutter revision", default=""),
    "prebuilt_manifest": Property(
        kind=str,
        help="Jiri manifest for prebuilt packages",
        default="fuchsia/prebuilts",
    ),
    "lockfiles": Property(
        kind=List(str),
        default=[],
        help=('The list of lockfiles to update in "${manifest}=${lockfile}"' " format"),
    ),
    # TODO: delete this property after we have full lockfile support in
    # integration repo
    "enforce_locks": Property(
        kind=bool, default=False, help="Whether to enforce locks from lockfiles"
    ),
    "dry_run": Property(
        kind=bool,
        default=False,
        help="Whether to dry-run the auto-roller (CQ+1 and abandon the change)",
    ),
    "debug_symbol_attribute": Property(
        kind=str,
        default="debug-symbols",
        help="Jiri attribute to match debug symbol packages",
    ),
    "debug_symbol_gcs_paths": Property(
        kind=List(list),
        default=(),
        help="GCS bucket and namespace pairs to upload debug symbols to",
    ),
}

FLUTTER_NAME = "external/github.com/flutter/flutter"
ENGINE_REMOTE = "https://chromium.googlesource.com/external/github.com/flutter/engine"
DART_SDK_NAME = "dart/sdk"
DEBUG_SYMBOL_PACKAGES = [
    "flutter/fuchsia-debug-symbols-x64",
    "flutter/fuchsia-debug-symbols-arm64",
]
FLUTTER_CIPD_PACKAGES = [
    "flutter/fuchsia",
    "flutter/sky_engine",
] + DEBUG_SYMBOL_PACKAGES
THIRD_PARTY_DART_PKG_NAME = "third_party/dart-pkg"
THIRD_PARTY_DART_PKG_PATH = ["third_party", "dart-pkg", "pub"]

COMMIT_MESSAGE = """\
[roll] Update {deps}

{logs}

Cq-Cl-Tag: roller-builder:{builder}
Cq-Cl-Tag: roller-bid:{build_id}
CQ-Do-Not-Cancel-Tryjobs: true"""

LOCAL_IMPORT_FORMAT = """\
<manifest>
  <imports>
    <localimport file="{local_manifest}"/>
  </imports>
</manifest>
"""

THIRD_PARTY_DART_PKG_COMMIT_MSG = """\
[roll] Update third-party dart packages

Updated:
{updated}
"""


def roll_changes(api, gerrit_host, deps, dry_run):
    """Rolls manifest changes in a git repository.

    Args:
      deps (dict[str]str): A map of dependencies that were updated to
      a log string, summarizing the update.
    """
    # Generate the commit message.
    commit_message = COMMIT_MESSAGE.format(
        deps=", ".join(deps.keys()),
        logs="\n".join(deps.itervalues()),
        builder=api.buildbucket.builder_name,
        build_id=api.buildbucket_util.id,
    )

    # Land the changes.
    return api.auto_roller.attempt_roll(
        gerrit_host,
        gerrit_project="integration",
        repo_dir=api.path["start_dir"].join("integration"),
        commit_message=commit_message,
        dry_run=dry_run,
    )


def update_deps(
    api,
    updated_deps,
    manifest_path,
    flutter_revision,
    flutter_manifest_path,
    dart_manifest_path,
    dart_third_party_pkg_manifest_path,
    prebuilt_manifest_path,
):
    """Updates dart- and flutter-related dependencies to be reflected in the roll.

    This method makes local changes to a checked out manifest repo.

    Args:
      updated_deps (OrderedDict): A dictionary mapping project/package name to
        a formatted log of the corresponding changes.
      manifest_path (Path): The path to the main checked out manifest.
      flutter_revision (str): The revision at which to checkout out
        flutter/flutter.
      flutter_manifest_path (Path): The path to the flutter manifest.
      dart_manifest_path (Path): The path to the dart manifest.
      dart_third_party_pkg_manifest_path (Path): The path to the manifest of
        dart's third-party dependencies.
      prebuilt_manifest_path (Path): The path to the prebuilt manifest.
    """
    # Set up a temporary sandbox directory to do the required manipulations to
    # roll flutter, flutter engine, and dart.
    sandbox_dir = api.path.mkdtemp("sandbox-flutter-dart")
    # Attempt to update the manifest with a new flutter revision.
    with api.step.nest("flutter/flutter"):
        flutter_remote = api.auto_roller.update_manifest_project(
            manifest=flutter_manifest_path,
            project_name=FLUTTER_NAME,
            revision=flutter_revision,
            updated_deps=updated_deps,
        )
        if not updated_deps:
            return

        # Get the flutter/flutter dependency on flutter/engine.
        flutter_path = sandbox_dir.join("flutter")
        api.git.checkout(
            url=flutter_remote, path=flutter_path, ref=flutter_revision,
        )
        engine_revision = api.file.read_text(
            name="read flutter engine version",
            source=flutter_path.join("bin", "internal", "engine.version"),
            test_data="xyz000",
        ).strip()

    # Attempt to update the manifest with a new engine revision.
    with api.step.nest("flutter/engine"):
        # Get the flutter/engine dependency on Dart & Skia.
        engine_path = sandbox_dir.join("engine")

        api.git.checkout(
            url=ENGINE_REMOTE, path=engine_path, ref=engine_revision,
        )

        # Update flutter prebuilts
        for prebuilt in FLUTTER_CIPD_PACKAGES:
            api.auto_roller.update_manifest_package(
                manifest=prebuilt_manifest_path,
                package_name=prebuilt,
                version="git_revision:%s" % engine_revision,
                updated_deps=updated_deps,
            )

    # Update fuchsia's third-party dart packages, not to be confused with
    # the previous updating of dart's own third-party packages.
    with api.step.nest("third-party dart packages"):
        third_party_dart_pkg_revision = api.dart_util.update_3p_packages(
            api.path["start_dir"]
        )
        api.auto_roller.update_manifest_project(
            manifest=dart_manifest_path,
            project_name=THIRD_PARTY_DART_PKG_NAME,
            revision=third_party_dart_pkg_revision,
            updated_deps=updated_deps,
        )


def RunSteps(
    api,
    manifest,
    remote,
    revision,
    dart_manifest,
    flutter_manifest,
    dart_third_party_pkg_manifest,
    prebuilt_manifest,
    lockfiles,
    enforce_locks,
    dry_run,
    debug_symbol_attribute,
    debug_symbol_gcs_paths,
):
    with api.context(infra_steps=True):
        api.jiri.init(use_lock_file=enforce_locks)
        api.jiri.import_manifest(
            manifest=manifest, remote=remote, name="integration",
        )
        api.jiri.update(run_hooks=False)

        flutter_revision = revision or api.buildbucket.build.input.gitiles_commit.id

        manifest_repo = api.path["start_dir"].join("integration")
        manifest_path = manifest_repo.join(manifest)
        flutter_manifest_path = manifest_repo.join(*flutter_manifest.split("/"))
        dart_manifest_path = manifest_repo.join(*dart_manifest.split("/"))
        dart_third_party_pkg_manifest_path = manifest_repo.join(
            *dart_third_party_pkg_manifest.split("/")
        )
        prebuilt_manifest_path = manifest_repo.join(*prebuilt_manifest.split("/"))

        updated_deps = OrderedDict()
        update_deps(
            api,
            updated_deps,
            manifest_path,
            flutter_revision,
            flutter_manifest_path,
            dart_manifest_path,
            dart_third_party_pkg_manifest_path,
            prebuilt_manifest_path,
        )
        # Update lockfiles
        with api.context(cwd=manifest_repo):
            for lock_entry in lockfiles:
                fields = lock_entry.split("=")
                lock = fields[1]
                api.jiri.resolve(
                    local_manifest=True, output=lock, manifests=[fields[0]]
                )

        if updated_deps:
            change = roll_changes(
                api, api.gerrit.host_from_remote_url(remote), updated_deps, dry_run
            )
            rolled = change and change.success
            flutter_fuchsia_pkg_name = "flutter/fuchsia"
            if (
                rolled
                and debug_symbol_gcs_paths
                and flutter_fuchsia_pkg_name in updated_deps
            ):
                with api.step.nest("fetch and upload debug symbols") as presentation:
                    flutter_fuchsia_version = api.jiri.package(
                        [flutter_fuchsia_pkg_name]
                    ).json.output[0]["version"]
                    presentation.logs[
                        "%s version" % flutter_fuchsia_pkg_name
                    ] = flutter_fuchsia_version
                    api.debug_symbols.fetch_and_upload(
                        packages=DEBUG_SYMBOL_PACKAGES,
                        version=flutter_fuchsia_version,
                        gcs_paths=debug_symbol_gcs_paths,
                    )

            if change:
                return change.raw_result()


def GenTests(api):
    project_names = {
        "flutter/flutter": FLUTTER_NAME,
        "dart sdk": DART_SDK_NAME,
        "third-party dart packages": THIRD_PARTY_DART_PKG_NAME,
    }
    noop_edit = lambda name: api.step_data(
        "%s.jiri edit %s" % (name, project_names[name]),
        api.json.output({"projects": []}),
    )

    def log_data(name):
        return api.gitiles.log("%s.log %s" % (name, project_names[name]), "A")

    flutter_check_data = api.jiri.read_manifest_element(
        manifest="topaz/flutter",
        element_name=FLUTTER_NAME,
        element_type="project",
        test_output={"remote": "https://fuchsia.googlesource.com/third_party/flutter",},
        nesting="flutter/flutter",
    )
    flutter_log_data = log_data("flutter/flutter")

    dart_sdk_check_data = api.jiri.read_manifest_element(
        manifest="topaz/dart",
        element_name=DART_SDK_NAME,
        element_type="project",
        test_output={"remote": "https://fuchsia.googlesource.com/third_party/dart",},
        nesting="dart sdk",
    )
    dart_sdk_log_data = log_data("dart sdk")

    third_party_dart_pkg_check_data = api.jiri.read_manifest_element(
        manifest="topaz/dart",
        element_name=THIRD_PARTY_DART_PKG_NAME,
        element_type="project",
        test_output={
            "remote": "https://fuchsia.googlesource.com/third_party/dart-pkg",
        },
        nesting="third-party dart packages",
    )
    third_party_dart_pkg_log_data = log_data("third-party dart packages")

    yield (
        api.test("noop roll")
        + api.properties(revision="abc123")
        + flutter_check_data
        + noop_edit("flutter/flutter")
    )

    yield (
        api.test("noop roll with lockfile")
        + api.properties(revision="abc123", lockfiles=["manifest/topaz=jiri.lock"])
        + flutter_check_data
        + noop_edit("flutter/flutter")
    )

    yield (
        api.test("flutter/flutter only")
        + api.properties(
            revision="abc123",
            debug_symbol_gcs_paths=[["foo-bucket", ""], ["bar-bucket", "baz"]],
        )
        + flutter_check_data
        + flutter_log_data
        + third_party_dart_pkg_log_data
        + third_party_dart_pkg_check_data
        + api.auto_roller.success(
            name="third-party dart packages.check for completion.check if done (0)"
        )
        + api.auto_roller.success()
    )

    yield (
        api.test("flutter/flutter and dart")
        + api.properties(revision="abc123")
        + flutter_check_data
        + flutter_log_data
        + third_party_dart_pkg_log_data
        + third_party_dart_pkg_check_data
        + api.auto_roller.success(
            name="third-party dart packages.check for completion.check if done (0)"
        )
        + api.auto_roller.success()
    )

    yield (
        api.test("flutter/flutter and dart dryrun")
        + api.properties(revision="abc123", dry_run=True)
        + flutter_check_data
        + flutter_log_data
        + third_party_dart_pkg_log_data
        + third_party_dart_pkg_check_data
        + api.auto_roller.success(
            name="third-party dart packages.check for completion.check if done (0)"
        )
        + api.auto_roller.dry_run_success()
    )

    yield (
        api.test("no revision")
        + flutter_check_data
        + flutter_log_data
        + third_party_dart_pkg_log_data
        + third_party_dart_pkg_check_data
        + api.auto_roller.success(
            name="third-party dart packages.check for completion.check if done (0)"
        )
        + api.auto_roller.success()
        + api.buildbucket.ci_build(revision="321abc")
    )

    yield (
        api.test("with debug symbols")
        + api.properties(
            revision="abc123",
            debug_symbol_gcs_paths=[["foo-bucket", ""], ["bar-bucket", "baz"]],
        )
        + flutter_check_data
        + flutter_log_data
        + third_party_dart_pkg_log_data
        + third_party_dart_pkg_check_data
        + api.auto_roller.success(name="check for completion.check if done (0)")
        + api.auto_roller.success(
            name="third-party dart packages.check for completion.check if done (0)"
        )
    )
