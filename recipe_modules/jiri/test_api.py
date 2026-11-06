# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from recipe_engine import recipe_test_api

from RECIPE_MODULES.fuchsia.jiri.api import JiriApi


class JiriTestApi(recipe_test_api.RecipeTestApi):
    # Exposed for use in examples
    EnsureFileVerificationError = JiriApi.EnsureFileVerificationError
    NoSuchProjectError = JiriApi.NoSuchProjectError
    RebaseError = JiriApi.RebaseError

    def read_manifest_element(
        self,
        element_name: str,
        test_output: dict[str, Any],
        nesting: str | None = None,
        step_name: str | None = None,
    ) -> recipe_test_api.TestData:
        """Mocks a call to JiriApi.read_manifest_element.

        Args:
          test_output (Dict): The data to use as JSON in the step's stdout response.

          (See JiriApi for docs on remaining args)

        Returns:
          recipe_test_api.TestData simulating a step to read data from a manifest.
        """
        # `manifest` and `element_type` are not used by this method.  Including them
        # as parameters is intentionally done for parity between this method's and
        # JiriApi.read_manifest_element's signatures.

        if not step_name:
            step_name = f"read manifest for {element_name}"
            if nesting:
                step_name = f"{nesting}.{step_name}"  # pragma: no cover
        step_output = self.m.json.output(test_output)
        return self.step_data(step_name, stdout=step_output)

    @property
    def example_snapshot(self) -> str:
        return """<manifest>
  <projects>
    <project name="manifest" path="manifest" remote="https://fuchsia.googlesource.com/manifest" revision="4c2b0da3c06341db5cebe4d02c78c93c3b2bd78b"/>
  </projects>
</manifest>"""

    @property
    def example_snapshot_diff(self) -> dict[str, Any]:
        return {
            "new_projects": [
                {
                    "name": "new_project",
                    "path": "path/to/new_project",
                    "relative_path": ".",
                    "remote": "http://example.com",
                    "revision": "abc",
                }
            ],
            "deleted_projects": [
                {
                    "name": "deleted_project",
                    "path": "path/to/deleted_project",
                    "relative_path": ".",
                    "remote": "http://example.com",
                    "revision": "def",
                }
            ],
            "updated_projects": [
                {
                    "name": "updated_project",
                    "path": "path/to/updated_project",
                    "relative_path": ".",
                    "remote": "http://example.com",
                    "revision": "ghi",
                    "old_revision": "GHI",
                    "cls": [
                        {
                            "number": "123",
                            "url": "http://example.com/c/123",
                            "commit": "123_abc",
                            "subject": "hello",
                        }
                    ],
                }
            ],
        }

    @property
    def example_source_manifest(self) -> dict[str, Any]:
        return {
            "directories": {
                "manifest": {
                    "git_checkout": {
                        "repo_url": "https://fuchsia.googlesource.com/manifest",
                        "revision": "4c2b0da3c06341db5cebe4d02c78c93c3b2bd78b",
                    }
                }
            }
        }

    def example_resolve_data(self, package: str) -> recipe_test_api.StepTestData:
        """Creates example data for jiri resolve subcommand.

        Args:
          package: A string with the package name to generate data for.

        Returns:
          A StepTestData with a multiline string in stdout. The multiline string
          has the subdirectory package in one line and the package, platforms and
          version in a second line.
        """
        test_data = [f"@Subdir {package}"]
        if package.endswith("${platform}"):
            prefix = package[0 : package.index("/${platform}")]
            platform_str = "%s/${platform=linux-amd64,mac-amd64} version:2.5.0" % (
                prefix
            )
            test_data.append(platform_str)
        else:
            test_data.append(f"{package} version:2.5.0")
        data = "\n".join(test_data)
        return self.m.raw_io.output_text(data)

    def example_edit(
        self,
        projects: Mapping[str, str],
        packages: Mapping[str, str],
        imports: Mapping[str, str],
    ) -> dict[str, list[dict[str, str]]]:
        """Creates example JSON output for the Jiri edit subcommand.

        The data returned by this command is similar to the data generated when
        `Jiri edit` is invoked with the -json-output flag.

        Args:
          projects (List(tuple)): A list of (name, revision) tuples representing
             projects to update in the manifest.
          packages (List(tuple)): A list of (name, version) tuples representing
             packages to update in the manifest.
          imports (List(tuple)): A list of (name, revision) tuples representing
             imports to update in the manifest.

        Returns:
          A dict representing JSON that matches the output of the Jiri edit
          subcommand. The dict has the following structure:

            {
              'projects': [
                {
                  'name': ...
                  'remote': ...
                  'path: ...
                  'old_revision': ...
                  'new_revision': ...
                },
                ...
              ],
              'packages': [
                {
                  'name': ...
                  'old_version': ...
                  'new_version': ...
                },
                ...
              ],
              'imports': [
                {
                  'name': ...
                  'remote': ...
                  'path: ...
                  'old_revision': ...
                  'new_revision': ...
                },
                ...
              ],
            }

          Where each entry in projects, packages, and imports is a dict representing
          an edit to a project, package, or import, respectively.
        """
        project_edits = [
            {
                "name": name,
                "remote": "http://example.com",
                "path": "/path/to/" + name,
                "old_revision": "[OLD_REVISION]",
                "new_revision": revision,
            }
            for name, revision in projects.items()
        ]

        package_edits = [
            {"name": name, "old_version": "[OLD_VERSION]", "new_version": version}
            for name, version in packages.items()
        ]

        import_edits = [
            {
                "name": name,
                "remote": "http://example.com",
                "path": "/path/to/" + name,
                "old_revision": "[OLD_REVISION]",
                "new_revision": revision,
            }
            for name, revision in imports.items()
        ]

        return {
            "projects": project_edits,
            "packages": package_edits,
            "imports": import_edits,
        }

    def project(self, projects: Any) -> recipe_test_api.StepTestData:
        """Provides test mock for the `project` method."""
        assert projects is not None
        return self.m.json.output(projects)

    def package(self, packages: Any) -> recipe_test_api.StepTestData:
        """Provides test mock for the `package` method."""
        assert packages is not None
        return self.m.json.output(packages)

    def snapshot(self, data: str) -> recipe_test_api.StepTestData:
        """Provides test mock for the `snapshot` method."""
        assert data is not None
        return self.m.raw_io.output_text(data, name="snapshot")

    def snapshot_diff(self, data: Any) -> recipe_test_api.StepTestData:
        """Provides test mock for the `snapshot_diff` method."""
        assert data is not None
        return self.m.json.output_stream(data, name="snapshot diff")

    def source_manifest(self, data: Any) -> recipe_test_api.StepTestData:
        """Provides test mock for the `source_manifest` method."""
        assert data is not None
        return self.m.json.output(data, name="source manifest")

    def project_pins(
        self,
        projects: Sequence[Mapping[str, Any]],
        step_name: str = "resolve project pins",
    ) -> recipe_test_api.TestData:
        """Mocks `api.jiri.project_pins(...)` with `projects`.

        Each dict in `projects` mirrors `Project` fields: requires `"name"` and
        may optionally specify `"path"`, `"remote"`, `"revision"`,
        `"gerrit_host"`, and `"pin"` (a dict with `"parent"`, and optional
        `"manifest"` and `"is_import"`).
        """
        paths_by_name: dict[str, str] = {}
        for raw in projects:
            name = raw["name"]
            default_path = (
                "[START_DIR]/fuchsia"
                if name == "fuchsia"
                else f"[START_DIR]/fuchsia/{name}"
            )
            paths_by_name.setdefault(name, str(raw.get("path", default_path)))

        jiri_projects: list[dict[str, Any]] = []
        for raw in projects:
            name = raw["name"]
            default_path = (
                "[START_DIR]/fuchsia"
                if name == "fuchsia"
                else f"[START_DIR]/fuchsia/{name}"
            )
            path = str(raw.get("path", default_path))
            pin = raw.get("pin")
            entry: dict[str, Any] = {
                "name": name,
                "path": path,
                "remote": raw.get("remote", f"https://fuchsia.googlesource.com/{name}"),
                "revision": raw.get("revision", f"{name}_rev"),
                "gerrithost": raw.get(
                    "gerrit_host", "https://fuchsia-review.googlesource.com"
                ),
            }
            if pin is None:
                entry["manifest"] = f"{path}/manifests/minimal"
                entry["import_manifest"] = "[START_DIR]/fuchsia/.jiri_manifest"
            else:
                parent = pin["parent"]
                manifest = pin.get("manifest", "manifest")
                is_import = bool(pin.get("is_import", False))
                if is_import:
                    entry["manifest"] = f"{path}/manifests/platform"
                    entry["import_manifest"] = f"{paths_by_name[parent]}/{manifest}"
                    entry["imported_by"] = parent
                else:
                    entry["manifest"] = f"{paths_by_name[parent]}/{manifest}"
                    entry["imported_by"] = parent
            jiri_projects.append(entry)

        jiri_projects.sort(key=lambda d: (d["name"], d["remote"]))
        return self.step_data(step_name, self.project(jiri_projects))
