# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for rolling flutter and dependencies.

This recipe rolls Flutter and related packages not to HEAD, but to a version
specified by a file that appears in a Fuchsia checkout. Essentially, it looks up
the version of Flutter used by a particular prebuilt package and rolls to that.
We use the fact that the prebuilt package successfully released and rolled into
fuchisa.git as a signal that the version of Flutter it uses is good.

In this recipe we are calling the file that indicates the desired versions of
Flutter (and dependencies) the "orchestrator file".

The orchestrator file is a json file of the following form:

{
 "flutter_version": "flutter_version_xyz",
 "engine_version": "engine_version_xyz",
 "skia_version": "skia_version_xyz",
 "dart_version": "dart_version_xyz"
}

For each package and project listed in the `rolling_packages_projects`
parameter, this recipe updates its jiri manifest to match the correct version
from the orchestrator file. If everything is already at the correct version, it
simply bails out with "nothing to roll".

Warning: If this recipe runs in dry mode it will still roll changes into
fuchsia dart 3p repository but the fuchsia tree won't pin to the latest
version. This is safe as the fuchsia dart 3p hash will be bumped only on a
successful roll of all the other dependencies.
"""

import base64
import re

from recipe_engine import post_process
from recipe_engine.config import List
from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/buildbucket_util",
    "fuchsia/debug_symbols",
    "fuchsia/git",
    "fuchsia/jiri",
    "fuchsia/python3",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
    "recipe_engine/url",
]

PROPERTIES = {
    "project": Property(kind=str, help="Jiri remote manifest project", default=None),
    "manifests": Property(
        kind=List(dict),
        help=(
            "A list of dictionaries with project, manifest and remote keys "
            "used to signal jiri wich manifests to synchronize. "
            'E.g. [{"project": "integration", "manifest": "other/dependency", '
            '      "remote": "sso://fuchsia/integration", '
            '      "lock_file": "integration/jiri.lock"}]'
        ),
    ),
    "locks": Property(
        kind=List(dict),
        help=(
            "A list of dictionaries with manifest and files keys used to "
            "signal jiri which lock files to update. "
            ' E.g. [{"manifest": "integration/fuchsia/flower", '
            '        "file": "integration/fuchsia/jiri.lock"}]'
        ),
    ),
    "owners": Property(
        kind=List(str),
        default=(),
        help=(
            "The owners responsible for watching this roller "
            '(example: "username@google.com").'
        ),
    ),
    "rolling_packages_projects": Property(
        kind=List(dict),
        default=(),
        help=(
            "A list of dictionaries with rolling package/project, type,"
            " and location to import_in. This is used to list the "
            "dependencies that should be updated: "
            'E.g. [{"name": "dart", "type": "package", '
            '       "import_in": "fuchsia/prebuilts", '
            '       "version_tag": "dart_version"}]'
        ),
    ),
    "dry_run": Property(
        kind=bool,
        default=False,
        help="Whether to dry-run the auto-roller (CQ+1 and abandon the change)",
    ),
    "debug_symbol_packages": Property(
        kind=List(str),
        default=(),
        help=(
            "A list of strings with the cipd packages containing debug "
            "symbols and their associated packages."
        ),
    ),
    "debug_symbol_gcs_buckets": Property(
        kind=List(str),
        default=(),
        help="GCS buckets to upload debug symbols to",
    ),
    "dart_pkg_manifest": Property(
        kind=str,
        help="Location to dart package manifest",
    ),
}

COMMIT_MESSAGE = """[roll] Roll {roller} packages and projects:

{packages}

Test: CQ"""

FLUTTER_GIT = "https://flutter.googlesource.com/mirrors/flutter"


def RunSteps(
    api,
    project,
    manifests,
    locks,
    owners,
    rolling_packages_projects,
    dry_run,
    debug_symbol_packages,
    debug_symbol_gcs_buckets,
    dart_pkg_manifest,
):
    with api.context(infra_steps=True):
        if owners:
            with api.step.nest("owners") as presentation:
                presentation.step_summary_text = ", ".join(owners)

        # Import manifests
        with api.step.nest("jiri-manifests") as presentation:
            api.jiri.init(use_lock_file=True)
            presentation.logs["manifests"] = api.json.dumps(manifests)
            for manifest_config in manifests:
                api.jiri.import_manifest(
                    manifest=manifest_config["manifest"],
                    remote=manifest_config["remote"],
                    name=manifest_config["project"],
                )
            api.jiri.update(run_hooks=False)
            with api.context(cwd=api.path["start_dir"]):
                api.jiri.run_hooks()

    version_dict = get_project_versions(api)

    # Roll all the dependencies
    package_msgs = []
    package_msg_template = "%s %s rolled from %s to %s"
    updated_packages_projects = set()
    with api.step.nest("edit jiri manifests"):
        for package_project in rolling_packages_projects:
            if package_project["type"] == "package":
                expected_version = (
                    f"git_revision:{version_dict[package_project['version_tag']]}"
                )
                changes = api.jiri.edit_manifest(
                    package_project["import_in"],
                    packages=[(package_project["name"], expected_version)],
                    name=package_project["name"],
                )
                # Sometimes only a subset of packages are updated. In those cases
                # the changes list is empty.
                if changes["packages"]:
                    updated_packages_projects.add(package_project["name"])
                    old_version = changes["packages"][0]["old_version"]
                    package_msgs.append(
                        package_msg_template
                        % (
                            "package",
                            package_project["name"],
                            old_version,
                            expected_version,
                        )
                    )
            else:
                expected_version = version_dict[package_project["version_tag"]]
                changes = api.jiri.edit_manifest(
                    package_project["import_in"],
                    name=package_project["name"],
                    projects=[(package_project["name"], expected_version)],
                )
                # Sometimes only a subset of projects are updated. In those cases
                # the changes list is empty.
                if changes["projects"]:
                    updated_packages_projects.add(package_project["name"])
                    old_version = changes["projects"][0]["old_revision"]
                    package_msgs.append(
                        package_msg_template
                        % (
                            "project",
                            package_project["name"],
                            old_version,
                            expected_version,
                        )
                    )

    if not updated_packages_projects:
        return api.auto_roller.nothing_to_roll()

    def update_lockfiles():
        with api.step.nest("update jiri lock files"):
            for lock in locks:
                api.jiri.resolve(
                    local_manifest=True,
                    output=lock["file"],
                    manifests=[lock["manifest"]],
                )

    # Update fuchsia's third-party dart packages (including flutter dependencies),
    # only if we are rolling a new version of dart-sdk.
    if "fuchsia/dart-sdk/${platform}" in updated_packages_projects:
        checkout_root = api.path["start_dir"]
        # Apply the manifest changes prior to running the script to update the
        # 3p packages, since updates made to projects/packages by the manifest
        # changes may affect the 3p updating process.
        update_lockfiles()
        with api.context(cwd=checkout_root):
            api.jiri.update(local_manifest=True)

        with api.step.nest("third-party dart packages") as presentation:
            rolled_hash = update_3p_packages(
                api=api,
                checkout_root=checkout_root,
                presentation=presentation,
                flutter_revision=version_dict["flutter_version"],
                owners=owners,
            )
            changes = api.jiri.edit_manifest(
                dart_pkg_manifest,
                name="third_party/dart-pkg",
                projects=[("third_party/dart-pkg", rolled_hash)],
            )

    update_lockfiles()

    message = COMMIT_MESSAGE.format(
        roller=api.buildbucket.builder_name,
        packages="\n\n".join(package_msgs),
        builder=api.buildbucket.builder_name,
        build_id=api.buildbucket_util.id,
    )

    # All the changes are happening inside one of the git cloned projects.
    # The "project" property points to the location of the project containing
    # the changes and we need to move to that directory for the roller to pick
    # up the changes.
    project_dir = api.path["start_dir"].join(*project.split("/"))
    with api.context(cwd=project_dir):
        change = api.auto_roller.attempt_roll(
            api.auto_roller.Options(
                remote=manifests[0]["remote"],
                dry_run=dry_run,
                roller_owners=owners,
            ),
            repo_dir=project_dir,
            commit_message=message,
        )
        rolled = change and change.success

    # Skip building and pushing Flutter debug symbols if a new version is not
    # provided or running in dry run mode. For dry run mode, dependencies won't
    # be available in the tree.
    if (
        rolled
        and debug_symbol_gcs_buckets
        and "flutter/fuchsia" in updated_packages_projects
        and debug_symbol_packages
        and not dry_run
    ):
        api.debug_symbols.fetch_and_upload(
            packages=debug_symbol_packages,
            version=f"git_revision:{version_dict['engine_version']}",
            buckets=debug_symbol_gcs_buckets,
        )

    return api.auto_roller.raw_result(change)


def get_project_versions(api):
    """Builds a version dictionary of flutter and dependent packages.

    flutter_version will be HEAD of latest candidate branch in flutter/flutter.
    engine_version will be the engine version rolled to flutter_version.
    dart_version will be the dart version rolled to engine_version.
    skia_version will be the skia version rolled to engine_version.

    Returns:
        A dictionary mapping the above keys to git hashes.
    """
    # Get HEAD of the latest candidate branch in flutter/flutter.
    branches = api.git.get_all_remote_branch_heads(url=FLUTTER_GIT)
    candidate_re = re.compile(r"flutter-([0-9]+).([0-9]+)-candidate.([0-9]+)$")

    # Parse candidates and filter non-candidates.
    branches = {
        candidate_re.search(name).groups(): rev
        for name, rev in branches.items()
        if candidate_re.search(name)
    }
    # Find the largest the candidate.
    largest_candidate = (0, 0, 0)
    flutter_revision = None
    for candidate in branches:
        if version_comparator(candidate, largest_candidate) > 0:
            largest_candidate = candidate
            flutter_revision = branches[candidate]

    # Get the engine revision corresponding with `flutter_revision`.
    engine_revision = base64.b64decode(
        api.url.get_text(
            f"https://flutter.googlesource.com/mirrors/flutter/+/{flutter_revision}/bin/internal/engine.version?format=TEXT",
            "Get engine revision",
        ).output
    ).decode("utf-8")
    engine_revision = parse_full_git_hash(engine_revision)

    # Get the dart & skia revisions corresponding with `engine_revision`.
    engine_deps = (
        base64.b64decode(
            api.url.get_text(
                f"https://flutter.googlesource.com/mirrors/engine/+/{engine_revision}/DEPS?format=TEXT",
                "Get engine dep revisions",
            ).output
        )
        .decode("utf-8")
        .split("\n")
    )
    dart_revision = [dep for dep in engine_deps if "'dart_revision':" in dep]
    dart_revision = parse_full_git_hash((dart_revision + ["None"])[0])
    skia_revision = [dep for dep in engine_deps if "'skia_revision':" in dep]
    skia_revision = parse_full_git_hash((skia_revision + ["None"])[0])

    return {
        "flutter_version": flutter_revision,
        "engine_version": engine_revision,
        "dart_version": dart_revision,
        "skia_version": skia_revision,
    }


def version_comparator(a, b):
    return int(a[0]) - int(b[0]) or int(a[1]) - int(b[1]) or int(a[2]) - int(b[2])


def parse_full_git_hash(line):
    match = re.search(r"[0-9a-f]{40}", line)
    assert match, f"Unable to determine git hash in '{line}'!"
    return match[0]


def update_3p_packages(
    api, checkout_root, presentation, flutter_revision, owners, dry_run=False
):
    """Updates fuchsia's third-party dart packages.

    Args:
        presentation (StepPresentation): A presentation to attach logs, etc. to.
        checkout_root (Path): Root path to checkouts.
        flutter_revision (Optional): A git hash within the flutter repo.
        owners (seq of str): Owners of the roller.
        dry_run (bool): Whether the roll will be allowed to complete or not.

    Returns:
        A string with third_party/dart-pkg/pub latest commit hash.
    """
    commit_msg = "[roll] Update third-party dart packages\n"
    packages_root = checkout_root.join("third_party", "dart-pkg", "pub")
    with api.context(cwd=packages_root):
        # Make sure third_party/dart-pkg is at origin/main before running the
        # update script to catch any manual commits that extend past the revision at
        # integration's HEAD.
        api.git("git fetch", "fetch", "origin")
        api.git("git checkout", "checkout", "origin/main")
        flutter_flags = (
            ["--flutter-revision", flutter_revision] if flutter_revision else []
        )
        api.python3(
            "update dart 3p packages",
            [
                checkout_root.join("scripts", "dart", "update_3p_packages.py"),
                "--debug",
            ]
            + flutter_flags,
        )
        change = api.auto_roller.attempt_roll(
            api.auto_roller.Options(
                remote="fuchsia.googlesource.com/third_party/dart-pkg",
                commit_untracked=True,
                dry_run=dry_run,
                roller_owners=owners,
            ),
            repo_dir=packages_root,
            commit_message=commit_msg,
        )
        # If we rolled changes, the final hash of the merged CL should
        # correspond to the remote HEAD. Otherwise, we can assume that local
        # HEAD is up to date with remote HEAD.
        current_hash = change.revision if change else api.git.get_hash()
        presentation.step_text = current_hash
    return current_hash


def GenTests(api):
    """Tests for cipd with dependents roller."""

    def properties(**kwargs):
        props = {
            "project": "integration",
            "manifests": [
                {
                    "project": "integration",
                    "manifest": "other/dependency",
                    "remote": "sso://fuchsia/integration",
                    "lock_file": "integration/jiri.lock",
                },
                {
                    "project": "integration",
                    "manifest": "fuchsia/flower",
                    "remote": "sso://fuchsia/integration",
                    "lock_file": "integration/fuchsia/jiri.lock",
                },
            ],
            "locks": [{"manifest": "a/b", "file": "a/b/jiri.lock"}],
            "validate_against_package": {
                "package": "flutter/fuchsia",
                "version_tag": "flutter_version",
            },
            "rolling_packages_projects": [
                {
                    "name": "dart/sdk",
                    "type": "project",
                    "import_in": "fuchsia/prebuilts",
                    "version_tag": "dart_version",
                },
                {
                    "name": "skia",
                    "type": "project",
                    "import_in": "fuchsia/prebuilts",
                    "version_tag": "skia_version",
                },
                {
                    "name": "flutter/fuchsia",
                    "type": "package",
                    "import_in": "fuchsia/prebuilts",
                    "version_tag": "engine_version",
                },
                {
                    "import_in": "integration/fuchsia/prebuilts",
                    "name": "fuchsia/dart-sdk/${platform}",
                    "type": "package",
                    "version_tag": "dart_version",
                },
            ],
            "owners": ["abc@gmail.com"],
            "dry_run": False,
            "debug_symbol_packages": ["flutter/fuchsia-debug-symbols-x64"],
            "debug_symbol_gcs_buckets": ["fuchsia-debug-symbols-shortlived"],
            "dart_pkg_manifest": "manifest/dart",
        }
        props.update(**kwargs)
        return api.properties(**props)

    remote_branch_heads = {
        "refs/heads/main": "12f5bb2064821020115eb172863068ffbb49943d",
        "refs/heads/CaseyHillers-patch-1": "e87d786e9d81b327ad958c2ea98c24b30186517c",
        "refs/heads/flutter-1.17-candidate.0": "aee9e94c21009bfc6c08f442eacde06f001c25f9",
        "refs/heads/flutter-1.17-candidate.1": "d14a301e419af7f3eff7cc3a49bf936c75d2b2f0",
        "refs/heads/flutter-1.18-candidate.0": "14f3a36abaace74aeba3e40001ce905336fef415",
        "refs/heads/flutter-2.2-candidate.0": "2f05751973f3ddfb5462f5ff4136c573ba4f39c9",
    }
    engine_revision = base64.b64encode(b"2962099077b36704071802ea5595f4a016a1c214\n")
    engine_depfile_content = base64.b64encode(
        b"""
        'flutter_git': 'https://flutter.googlesource.com',
        'fuchsia_git': 'https://fuchsia.googlesource.com',
        'skia_git': 'https://skia.googlesource.com',
        'skia_revision': '7fab38d97acec313f1a5e9d416c8400837a5149a',

        # When updating the Dart revision, ensure that all entries that are
        # dependencies of Dart are also updated to match the entries in the
        # Dart SDK's DEPS file for that revision of Dart. The DEPS file for
        # Dart is: https://github.com/dart-lang/sdk/blob/main/DEPS.
        # You can use //tools/dart/create_updated_flutter_deps.py to produce
        # updated revision list of existing dependencies.
        'dart_revision': '23dd6970547945e0308def083c915fce8965beed',

        'src/third_party/dart':
        Var('dart_git') + '/sdk.git' + '@' + Var('dart_revision'),

        'src/third_party/skia':
        Var('skia_git') + '/skia.git' + '@' +  Var('skia_revision'),

        'src/third_party/wuffs':
        Var('skia_git') + '600cd96cf47788ee3a74b40a6028b035c9fd6a61',
    """
    )
    jiri_no_changes_output = api.json.output(api.jiri.example_edit([], []))

    yield (
        api.buildbucket_util.test("nothing_to_roll")
        + properties()
        + api.git.get_all_remote_branch_heads("git ls-remote", remote_branch_heads)
        + api.url.text("Get engine revision", engine_revision)
        + api.url.text("Get engine dep revisions", engine_depfile_content)
        + api.step_data("edit jiri manifests.dart/sdk", jiri_no_changes_output)
        + api.step_data("edit jiri manifests.skia", jiri_no_changes_output)
        + api.step_data("edit jiri manifests.flutter/fuchsia", jiri_no_changes_output)
        + api.step_data(
            "edit jiri manifests.fuchsia/dart-sdk/${platform}", jiri_no_changes_output
        )
    )

    yield (
        api.buildbucket_util.test(
            "everything_to_roll", builder="flutter-dependents-roller"
        )
        + properties()
        + api.git.get_all_remote_branch_heads("git ls-remote", remote_branch_heads)
        + api.url.text("Get engine revision", engine_revision)
        + api.url.text("Get engine dep revisions", engine_depfile_content)
        + api.auto_roller.success()
        + api.auto_roller.success(
            name="third-party dart packages.check for completion.check if done (0)"
        )
    )

    yield (
        api.buildbucket_util.test("roll_neither_flutter_nor_dart")
        + properties()
        + api.git.get_all_remote_branch_heads("git ls-remote", remote_branch_heads)
        + api.url.text("Get engine revision", engine_revision)
        + api.url.text("Get engine dep revisions", engine_depfile_content)
        + api.step_data("edit jiri manifests.dart/sdk", jiri_no_changes_output)
        # Default response (an update happened) for skia.
        + api.step_data("edit jiri manifests.flutter/fuchsia", jiri_no_changes_output)
        + api.step_data(
            "edit jiri manifests.fuchsia/dart-sdk/${platform}", jiri_no_changes_output
        )
        + api.auto_roller.success()
    )

    yield (
        api.buildbucket_util.test("roll_flutter_package_alone")
        + properties()
        + api.git.get_all_remote_branch_heads("git ls-remote", remote_branch_heads)
        + api.url.text("Get engine revision", engine_revision)
        + api.url.text("Get engine dep revisions", engine_depfile_content)
        + api.step_data("edit jiri manifests.dart/sdk", jiri_no_changes_output)
        + api.step_data("edit jiri manifests.skia", jiri_no_changes_output)
        # Default response (an update happened) for flutter/fuchsia.
        + api.step_data(
            "edit jiri manifests.fuchsia/dart-sdk/${platform}", jiri_no_changes_output
        )
        + api.auto_roller.success()
    )

    yield (
        api.buildbucket_util.test("roll_dart_sdk_package_alone")
        + properties()
        + api.git.get_all_remote_branch_heads("git ls-remote", remote_branch_heads)
        + api.url.text("Get engine revision", engine_revision)
        + api.url.text("Get engine dep revisions", engine_depfile_content)
        + api.step_data("edit jiri manifests.dart/sdk", jiri_no_changes_output)
        + api.step_data("edit jiri manifests.skia", jiri_no_changes_output)
        + api.step_data("edit jiri manifests.flutter/fuchsia", jiri_no_changes_output)
        # Default response (an update happened) for fuchsia/dart-sdk/${platform}.
        + api.auto_roller.success()
        + api.auto_roller.success(
            name="third-party dart packages.check for completion.check if done (0)"
        )
    )

    yield (
        api.buildbucket_util.test("dry_run")
        + properties(dry_run=True)
        + api.git.get_all_remote_branch_heads("git ls-remote", remote_branch_heads)
        + api.url.text("Get engine revision", engine_revision)
        + api.url.text("Get engine dep revisions", engine_depfile_content)
        + api.auto_roller.success()
        + api.auto_roller.success(
            name="third-party dart packages.check for completion.check if done (0)"
        )
    )

    yield (
        api.buildbucket_util.test("invalid_engine_revision", status="INFRA_FAILURE")
        + properties()
        + api.git.get_all_remote_branch_heads("git ls-remote", remote_branch_heads)
        + api.url.text("Get engine revision", base64.b64encode(b"2962099\n"))
        + api.expect_exception("AssertionError")
        + api.post_process(
            post_process.ResultReason,
            "Uncaught Exception: AssertionError('Unable to determine git hash in '2962099\n'!')",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("no_dart_skia_revision", status="INFRA_FAILURE")
        + properties()
        + api.git.get_all_remote_branch_heads("git ls-remote", remote_branch_heads)
        + api.url.text("Get engine revision", engine_revision)
        + api.url.text("Get engine dep revisions", base64.b64encode(b"dart_revision"))
        + api.expect_exception("AssertionError")
        + api.post_process(
            post_process.ResultReason,
            "Uncaught Exception: AssertionError('Unable to determine git hash in 'None'!')",
        )
        + api.post_process(post_process.DropExpectation)
    )
