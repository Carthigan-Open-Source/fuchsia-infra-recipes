# Copyright 2015 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/jiri",
    "fuchsia/status_check",
    "recipe_engine/context",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/properties",
]

PROPERTIES = {
    "override": Property(
        kind=bool,
        help="Whether to override the imported manifest with "
        + "commit's given revision.",
        default=False,
    ),
}


def RunSteps(api, override):
    # Setup a new jiri root.
    api.jiri.init("dir", use_lock_file=True, attributes=["a", "b"], skip_partial=["c"])

    # Get jiri executable.
    assert api.jiri.jiri

    # Import the manifest.
    api.jiri.import_manifest(
        "minimal",
        "https://fuchsia.googlesource.com",
        name="manifest",
        revision="c22471f4e3f842ae18dd9adec82ed9eb78ed1127",
        overwrite=True,
    )

    # Import the manifest with a remote branch.
    api.jiri.import_manifest(
        "minimal",
        "https://fuchsia.googlesource.com",
        name="manifest",
        revision="c22471f4e3f842ae18dd9adec82ed9eb78ed1127",
        remote_branch="master",
        overwrite=True,
    )

    if override:
        api.jiri.override(
            project="garnet",
            remote="https://fuchsia.googlesource.com/garnet",
            new_revision="abcd1234",
        )

    # Download all projects.
    with api.context(cwd=api.path["start_dir"]):
        api.jiri.update(
            gc=True,
            snapshot="snapshot",
            local_manifest=True,
            override_optional=True,
            timeout=10 * 60,
        )

    # Edit manifest.
    api.jiri.edit_manifest(
        "minimal",
        projects=["a", ("b", "c22471f4e3f842ae18dd9adec82ed9eb78ed1127")],
        imports=["c", ("d", "fc4dc762688d2263b254208f444f5c0a4b91bc07")],
        packages=[("e", "z1R_-lysycEAb35RDsLgM0YfqCwIT4zvu5_lCVPV37gC")],
    )

    # Resolve CIPD lock file.
    api.jiri.resolve(
        local_manifest=True,
        enable_project_lock=True,
        enable_package_lock=True,
        output=api.path["cleanup"],
        manifests=["topaz/topaz",],
    )

    # Read a project from the manifest.
    project_dict = api.jiri.read_manifest_element(
        manifest="minimal", element_type="project", element_name="test/project",
    )
    # For the sake of testing, assert all values are filled in if the project was
    # found.
    if project_dict.get("name"):
        assert project_dict == {
            "gerrithost": "project_gerrit_host",
            "githooks": "project_githooks",
            "historydepth": "project_historydepth",
            "name": "project_name",
            "path": "project_path",
            "remote": "project_remote",
            "revision": "project_revision",
        }
    else:
        # Otherwise just assert no info was found and the dict is empty.
        assert not project_dict

    # Read an import from the manifest.
    element_dict = api.jiri.read_manifest_element(
        manifest="minimal", element_type="import", element_name="test/import",
    )
    # Just assert the dict is either empty or non-empty rather than repeat the
    # above checks with more mock data.
    if not element_dict.get("name"):
        assert not element_dict

    # Read a package from the manifest.
    element_dict = api.jiri.read_manifest_element(
        manifest="minimal", element_type="package", element_name="test/package",
    )
    # Just assert the dict is either empty or non-empty rather than repeat the
    # above checks with more mock data.
    if not element_dict.get("name"):
        assert not element_dict

    # Run hooks separately.
    api.jiri.update(rebase_tracked=True, run_hooks=False)
    with api.context(cwd=api.path["start_dir"]):
        api.jiri.run_hooks(local_manifest=True, fetch_packages=False)

    # Fetch packages separately.
    with api.context(cwd=api.path["start_dir"]):
        api.jiri.update(rebase_tracked=True, fetch_packages=False)
    api.jiri.fetch_packages(local_manifest=True)

    # Take a snapshot.
    api.jiri.snapshot()

    # Take diff between snapshots.
    snapshot_file_1 = api.path.mkstemp()
    snapshot_file_2 = api.path.mkstemp()
    api.jiri.snapshot(snapshot_file=snapshot_file_1)
    api.jiri.snapshot(snapshot_file=snapshot_file_2)
    api.jiri.diff(
        snapshot_file_1=snapshot_file_1, snapshot_file_2=snapshot_file_2,
    )

    # Generate source manifest.
    api.jiri.source_manifest()

    # Get information about the project.
    api.jiri.project(["test"])

    # Get information about a remote project.
    api.jiri.project(["remote-test-project"], list_remote=True)

    # Get information about a package.
    api.jiri.package(["test/package"])

    # Patch in an existing change.
    api.jiri.patch(
        "refs/changes/1/2/3",
        host="https://fuchsia-review.googlesource.com",
        project="test",
        delete=True,
        force=True,
    )


def GenTests(api):
    yield (
        api.status_check.test("basic_ci")
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="import",
            element_name="test/import",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="project",
            element_name="test/project",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="package",
            element_name="test/package",
            test_output=api.jiri.read_manifest_project_output,
        )
    )

    yield (
        api.status_check.test("basic_ci_mac")
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="import",
            element_name="test/import",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="project",
            element_name="test/project",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="package",
            element_name="test/package",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.platform.name(name="mac")
    )

    yield (
        api.status_check.test("ci_with_override")
        + api.properties(override=True)
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="import",
            element_name="test/import",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="project",
            element_name="test/project",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="package",
            element_name="test/package",
            test_output=api.jiri.read_manifest_project_output,
        )
    )

    # This should result in an infra failure.
    yield (
        api.status_check.test("patch_error", status="failure")
        + api.step_data("jiri patch", retcode=1)
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="import",
            element_name="test/import",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="project",
            element_name="test/project",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="package",
            element_name="test/package",
            test_output=api.jiri.read_manifest_project_output,
        )
    )

    # Either of these patch failures should result in a non-infra failure.
    for name, exc_type in {
        "patch_no_such_project": api.jiri.NoSuchProjectError,
        "patch_rebase_error": api.jiri.RebaseError,
    }.items():
        yield (
            api.status_check.test(name, status="failure")
            + api.step_data("jiri patch", retcode=exc_type.EXIT_CODE)
            + api.jiri.read_manifest_element(
                manifest="minimal",
                element_type="import",
                element_name="test/import",
                test_output=api.jiri.read_manifest_project_output,
            )
            + api.jiri.read_manifest_element(
                manifest="minimal",
                element_type="project",
                element_name="test/project",
                test_output=api.jiri.read_manifest_project_output,
            )
            + api.jiri.read_manifest_element(
                manifest="minimal",
                element_type="package",
                element_name="test/package",
                test_output=api.jiri.read_manifest_project_output,
            )
        )

    # This should result in a non-infra failure.
    yield (
        api.status_check.test(
            "cipd_ensure_file_verify_error_runhooks", status="failure"
        )
        + api.step_data(
            "jiri run-hooks", retcode=api.jiri.EnsureFileVerificationError.EXIT_CODE
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="import",
            element_name="test/import",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="project",
            element_name="test/project",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="package",
            element_name="test/package",
            test_output=api.jiri.read_manifest_project_output,
        )
    )

    # This should result in a non-infra failure.
    yield (
        api.status_check.test(
            "cipd_ensure_file_verify_error_fetch_packages", status="failure"
        )
        + api.step_data(
            "jiri fetch-packages",
            retcode=api.jiri.EnsureFileVerificationError.EXIT_CODE,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="import",
            element_name="test/import",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="project",
            element_name="test/project",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="package",
            element_name="test/package",
            test_output=api.jiri.read_manifest_project_output,
        )
    )

    yield (
        api.status_check.test("missing_manifest_project_data")
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="import",
            element_name="test/import",
            test_output={},
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="project",
            element_name="test/project",
            test_output={},
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="package",
            element_name="test/package",
            test_output={},
        )
    )

    yield (
        api.status_check.test("example_resolve_with_platform")
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="import",
            element_name="test/import",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="project",
            element_name="test/project",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="package",
            element_name="test/package",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.step_data(
            "jiri resolve",
            stdout=api.jiri.example_resolve_data("public/package/${platform}"),
        )
    )
    yield (
        api.status_check.test("example_resolve_no_platform")
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="import",
            element_name="test/import",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="project",
            element_name="test/project",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="package",
            element_name="test/package",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.step_data(
            "jiri resolve", stdout=api.jiri.example_resolve_data("public/package")
        )
    )

    yield (
        api.status_check.test("basic_ci_experiments")
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="import",
            element_name="test/import",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="project",
            element_name="test/project",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.jiri.read_manifest_element(
            manifest="minimal",
            element_type="package",
            element_name="test/package",
            test_output=api.jiri.read_manifest_project_output,
        )
        + api.properties(**{"experimental.partial_checkout": True})
    )
