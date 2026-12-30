# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api, step_data

if TYPE_CHECKING:
    from . import DEPS, TEST_API


@dataclass(frozen=True)
class ManifestPin:
    """Where a project's revision is pinned in its parent project."""

    parent: str
    manifest: config_types.Path
    is_import: bool


@dataclass(frozen=True)
class Project:
    """A repository in a Jiri checkout and where it's pinned."""

    name: str
    path: config_types.Path
    remote: str
    revision: str
    gerrit_host: str = ""
    # None only for the root project.
    pin: ManifestPin | None = None


class JiriApi(recipe_api.RecipeApi):
    """JiriApi provides support for Jiri managed checkouts."""

    m: DEPS
    test_api: TEST_API

    ManifestPin = ManifestPin
    Project = Project

    MANIFEST_OPERATION_TIMEOUT = datetime.timedelta(minutes=5)
    RESOLVE_TIMEOUT = datetime.timedelta(minutes=15)

    # If a patch fails because the specified project is not in the
    # checkout, it probably means someone triggered a builder on a CL
    # that's not part of the builder's checkout. This is not an infra
    # issue.
    class NoSuchProjectError(recipe_api.StepFailure):
        # Keep in sync with
        # https://fuchsia.googlesource.com/jiri/+/main/cmd/jiri/patch.go
        EXIT_CODE = 23

    # A failure to rebase is closer to user error than an infra failure.
    # It can be fixed by the user by rebasing their change and then
    # retrying the patch. The infrastructure is working properly.
    class RebaseError(recipe_api.StepFailure):
        # Keep in sync with
        # https://fuchsia.googlesource.com/jiri/+/main/cmd/jiri/patch.go
        EXIT_CODE = 24

    # A failure in `cipd verify-ensure-file` indicates a missing or
    # malformed package entry. This most often represents a user error
    # when modifying jiri manifests in integration.
    class EnsureFileVerificationError(recipe_api.StepFailure):
        EXIT_CODE = 25

    @property
    def jiri(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/tools/jiri/${platform}",
        )

    def init(
        self,
        directory: config_types.Path | None = None,
        dissociate: bool = False,
        attributes: Iterable[str] = (),
        partial: bool = False,
        use_shared_cache: bool = False,
        **kwargs: Any,
    ) -> step_data.StepData:
        """
        Args:
          directory (str): The directory to init a .jiri_root/ in.
          attributes (seq(str)): A list of attributes used to identify optional
            projects to be added to the checkout.
          partial (bool): Whether to use a partial checkout.
          use_shared_cache (bool): Whether to use the shared cache.

        Returns:
          A step to provide structured info on existing projects and branches.
        """
        cache_path = self.m.path.cache_dir / "git"
        if use_shared_cache and directory:
            cache_path = directory / ".jiri_cache"

        cmd = [
            "init",
            "-analytics-opt=false",
            "-rewrite-sso-to-https=true",
            "-cache",
            cache_path,
            f"-fetch-optional={','.join(attributes)}",
        ]
        if dissociate:
            cmd.append("-dissociate=true")
        if partial:
            cmd.append("-partial=true")
        if directory:
            cmd.append(directory)

        step = self._run(*cmd, **kwargs)

        # Populate .jiri_root/bin/jiri inside the checkout so build actions
        # running inside nsjail (which mounts the checkout directory) can
        # invoke `//.jiri_root/bin/jiri` just like in local checkouts.
        jiri_bin_dir = (
            (directory or self.m.context.cwd or self.m.path.start_dir)
            / ".jiri_root"
            / "bin"
        )
        self.m.file.ensure_directory("ensure .jiri_root/bin", jiri_bin_dir)
        # CIPD binaries have 0555 (read-only) permissions, which file.copy
        # preserves on the destination. Remove any existing binary first so
        # reused checkouts do not fail with EACCES when overwriting.
        self.m.file.remove(
            "remove existing .jiri_root/bin/jiri",
            jiri_bin_dir / "jiri",
        )
        self.m.file.copy(
            "install .jiri_root/bin/jiri",
            self.jiri,
            jiri_bin_dir / "jiri",
        )

        return step

    def project(
        self,
        projects: Sequence[str] = (),
        local_manifest: bool = False,
        local_manifest_projects: Iterable[str] = (),
        list_remote: bool = False,
        out: config_types.Path | None = None,
        test_data: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """
        Args:
          projects (List): A heterogeneous list of strings representing the name of
            projects to list info about (defaults to all).
          list_remote (bool): Show remote projects and include manifest paths.
          out (str): Path to write json results to, with the following schema:
            [
              {
                "name": "foo",
                "path": "/absolute/path/to/checkout/foo",
                "relativePath": "foo",
                "remote": "https://fuchsia.googlesource.com/foo",
                "revision": "af8fd6138748bc11d31a5bde3303cdc19c7e04e9",
                "current_branch": "main",
                "branches": [
                  "main"
                ]
              }
              ...
            ]
            If list_remote is True, "manifest": "local/path/to/manifest" will
            be included in the schema.

        Returns:
          A step to provide structured info on existing projects and branches.
        """
        cmd = [
            "project",
            "-json-output",
            self.m.json.output(leak_to=out),
        ]
        if local_manifest:
            cmd.append("-local-manifest")
        if local_manifest_projects:
            cmd.extend(
                [f"-local-manifest-project={p}" for p in local_manifest_projects]
            )
        if list_remote:
            cmd.append("-list-remote-projects")
        cmd.extend(projects)

        if test_data is None:
            cwd = self.m.context.cwd or self.m.path.start_dir
            test_data = [
                {
                    "name": p,
                    "path": str(cwd / p),
                    "relativePath": p,
                    "remote": "https://fuchsia.googlesource.com/" + p,
                    "revision": "c22471f4e3f842ae18dd9adec82ed9eb78ed1127",
                    "current_branch": "",
                    "branches": ["(HEAD detached at c22471f)"],
                }
                for p in projects
            ]
            if list_remote:
                for p_info in test_data:
                    p_info["manifest"] = self.m.path.join(p_info["name"], "manifest")

        return self._run(
            *cmd, step_test_data=lambda: self.test_api.project(test_data), **kwargs
        )

    def package(
        self,
        packages: Sequence[str],
        out: config_types.Path | None = None,
        test_data: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """
        Args:
          packages (List): A heterogeneous list of strings representing the name of
            packages to list info about (empty seq means all).
          out (str): Path to write json results to, with the following schema:
            [
              {
                "name": "fuchsia/foo/linux-arm64",
                "path": "local/path/to/fuchsia/foo/linux-arm64",
                "manifest": "local/path/to/fuchsia/manifest",
                "version": "git_revision:2c0292589d87f2abe69031b368f957687794eafc"
              }
              ...
            ]

        Returns:
          A step to provide structured info on existing packages.
        """
        cmd = ["package", "-json-output", self.m.json.output(leak_to=out)]
        cmd.extend(packages)

        if test_data is None:
            test_data = [
                {
                    "name": p,
                    "path": str(self.m.path.start_dir.joinpath("path", "to", p)),
                    "version": "git_revision:0f3fc5584ab59ed7d53db93f5bd89d61f8fee337",
                    "manifest": str(self.m.path.start_dir.joinpath(p, "manifest")),
                }
                for p in packages
            ]

        step = self._run(*cmd, step_test_data=lambda: self.test_api.package(test_data))

        # Jiri will silently not return any packages that don't exist in the
        # checkout. Turn this into a loud failure.
        missing = set(packages) - {p["name"] for p in step.json.output}
        if missing:
            step.presentation.step_text = f"some packages were not found: {missing}"
            step.presentation.status = self.m.step.INFRA_FAILURE
            self.m.step.raise_on_failure(step)

        return step.json.output

    def check_clean(self) -> step_data.StepData:
        """Check whether all repos in the checkout are in a clean state."""
        cmd = ["check-clean"]
        return self._run(*cmd)

    def clean(self) -> step_data.StepData:
        """Run `git clean` in all repos."""
        return self._run(
            "runp",
            "--",
            "git",
            "clean",
            "--force",
            "-d",  # Recursively remove contents of untracked directories.
            name="git clean",
        )

    def update(
        self,
        gc: bool = False,
        rebase_tracked: bool = False,
        detach: bool = False,
        local_manifest: bool = False,
        local_manifest_projects: Iterable[str] = (),
        run_hooks: bool = True,
        fetch_packages: bool = True,
        snapshot: config_types.Path | str | None = None,
        override_optional: bool = False,
        packages_to_skip: Iterable[str] = (),
        **kwargs: Any,
    ) -> step_data.StepData:
        cmd = [
            "update",
            # Recipes should always use the pinned version of Jiri for
            # determinism and so that bugs introduced at HEAD don't immediately
            # break infra, so disable auto-updates.
            "-autoupdate=false",
            # Git retries are handled elsewhere in the Infra stack, there is not
            # need for Jiri to independently retry Git operations. Additionally
            # the Jiri attempts are strictly retry loops with no backoff which
            # is considered suboptimal.
            "-attempts=1",
        ]
        env = {}
        if gc:
            cmd.append("-gc=true")
        if rebase_tracked:
            cmd.append("-rebase-tracked")
        if detach:
            cmd.append("-detach")
        if local_manifest:
            cmd.append("-local-manifest=true")
        if local_manifest_projects:
            cmd.extend(
                [f"-local-manifest-project={p}" for p in local_manifest_projects]
            )
        if not run_hooks:
            cmd.append("-run-hooks=false")
        else:
            env.update(self.runhooks_env)
        if not fetch_packages:
            cmd.append("-fetch-packages=false")
        else:
            cmd.extend([f"-package-to-skip={p}" for p in packages_to_skip])
        if override_optional:
            cmd.append("-override-optional=true")
        if snapshot is not None:
            cmd.append(snapshot)

        with self.m.cache.guard(cache="git"):
            return self._run(*cmd, **kwargs)

    def run_hooks(
        self,
        local_manifest: bool = False,
        local_manifest_projects: Iterable[str] = (),
        fetch_packages: bool = True,
        hook_timeout_secs: int | None = None,
        packages_to_skip: Iterable[str] = (),
        attempts: int = 3,
    ) -> step_data.StepData:
        cmd = [
            "run-hooks",
            f"-attempts={int(attempts)}",
        ]
        # Note: when fetching packages, Jiri sets the timeout to 5x the hook
        # timeout. The flag expects a value in minutes.
        if hook_timeout_secs:
            cmd.append(f"-hook-timeout={int(hook_timeout_secs / 60)}")
        if local_manifest:
            cmd.append("-local-manifest=true")
        if local_manifest_projects:
            cmd.extend(
                [f"-local-manifest-project={p}" for p in local_manifest_projects]
            )
        if not fetch_packages:
            cmd.append("-fetch-packages=false")
        else:
            cmd.extend([f"-package-to-skip={p}" for p in packages_to_skip])
        with self.m.context(env=self.runhooks_env):
            try:
                return self._run(*cmd)
            except self.m.step.StepFailure as e:
                if e.retcode == self.EnsureFileVerificationError.EXIT_CODE:
                    raise self.EnsureFileVerificationError("bad cipd package entry")
                raise

    def fetch_packages(
        self,
        local_manifest_projects: Iterable[str] = (),
        packages_to_skip: Iterable[str] = (),
        timeout_mins: int = 100,
        attempts: int = 3,
    ) -> step_data.StepData:
        cmd = [
            "fetch-packages",
            f"-attempts={int(attempts)}",
            f"-fetch-packages-timeout={int(timeout_mins)}",
        ]
        cmd.extend([f"-local-manifest-project={p}" for p in local_manifest_projects])
        cmd.extend([f"-package-to-skip={p}" for p in packages_to_skip])
        with self.m.context(env=self.runhooks_env):
            try:
                return self._run(*cmd)
            except self.m.step.StepFailure as e:
                if e.retcode == self.EnsureFileVerificationError.EXIT_CODE:
                    raise self.EnsureFileVerificationError("bad cipd package entry")
                raise

    def import_manifest(
        self,
        manifest: str,
        remote: str,
        name: str | None = None,
        revision: str | None = None,
        overwrite: bool = False,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Imports manifest into Jiri project.

        Args:
          manifest (str): A file within the repository to use.
          remote (str): A remote manifest repository address.
          name (str): The name of the remote manifest project.
          revision (str): A revision to checkout for the remote.

        Returns:
          A step result.
        """
        cmd = ["import"]
        if name:
            cmd.extend(["-name", name])
        if overwrite:
            cmd.extend(["-overwrite=true"])

        if revision:
            cmd.extend(["-revision", revision])

        cmd.extend([manifest, remote])

        return self._run(*cmd, **kwargs)

    def get_import_revision(
        self,
        import_name: str,
        manifest: str | config_types.Path = ".jiri_manifest",
        test_data: str | None = None,
        **kwargs: Any,
    ) -> str | None:
        """Return the git revision of the given import.

        Args:
          import_name (str): The name of the import to get the version of.
          manifest (str): The path to the manifest, relative to jiri root.
          kwargs (dict): Passed through to api.step().

        Returns:
          A git revision, or None if `ok_ret` was set and the command failed
          (e.g. because it was run outside a Jiri root).
        """
        cmd = [
            "manifest",
            "-element",
            import_name,
            "-template={{.Revision}}",
            manifest,
        ]
        step = self._run(
            *cmd,
            stdout=self.m.raw_io.output_text(),
            step_test_data=lambda: self.m.raw_io.test_api.stream_output_text(test_data),
            **kwargs,
        )
        if step.retcode:
            return None
        return step.stdout.strip()

    def edit_manifest(
        self,
        manifest: str | config_types.Path,
        *,
        projects: dict[str, str] | None = None,
        packages: dict[str, str] | None = None,
        imports: dict[str, str] | None = None,
        test_data: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Creates a step to edit a Jiri manifest.

        Args:
          manifest (str): Path to the manifest to edit relative to the project root.
            e.g. "manifest/zircon"
          projects (dict): A mapping from project name to new revision.
          packages (dict): A mapping from package name to new version.

        Returns:
          A step to edit the manifest.
        """
        projects = projects or {}
        packages = packages or {}
        imports = imports or {}

        cmd = [
            "edit",
            "-json-output",
            self.m.json.output(),
        ]

        for proj, revision in projects.items():
            cmd.extend(["-project", f"{proj}={revision}"])

        for pkg, version in packages.items():
            cmd.extend(["-package", f"{pkg}={version}"])

        for imp, revision in imports.items():
            cmd.extend(["-import", f"{imp}={revision}"])

        cmd.extend([manifest])

        if test_data is None:
            test_data = self.test_api.example_edit(
                projects=projects, packages=packages, imports=imports
            )

        kwargs.setdefault("timeout", self.MANIFEST_OPERATION_TIMEOUT)
        return self._run(
            *cmd, step_test_data=lambda: self.test_api.project(test_data), **kwargs
        ).json.output

    def patch(
        self,
        ref: str,
        host: str | None = None,
        project: str | None = None,
        delete: bool = True,
        force: bool = True,
        rebase: bool = False,
        rebase_branch: str = "",
        rebase_revision: str = "",
    ) -> step_data.StepData:
        """Patches in a CL to the current workspace.

        Args:
          ref (str): The git ref to patch in.
          host (str): The gerrit host from which to retrieve the ref.
          project (str): The gerrit project (repo) from which to retrieve the ref.
          delete (bool): Delete the existing branch if already exists.
          force (bool): Use -force when deleting the existing branch.
          rebase (bool): Rebase the patch on top of rebase_branch or
            rebase_revision after downloading it.
          rebase_branch (str): The branch on which to rebase.
          rebase_revision (str): The revision on which to rebase.

        Raises:
          RebaseError: If the command failed due to being unable to rebase the
            patch on top of HEAD.
        Returns:
          StepData for the patch step.
        """
        cmd = ["patch"]
        if host:
            cmd.extend(["-host", host])
        if project:
            cmd.extend(["-project", project])
        if delete:
            cmd.extend(["-delete=true"])
        if force:
            cmd.extend(["-force=true"])
        if rebase:  # pragma: no cover
            cmd.extend(["-rebase=true"])
        if rebase_branch:  # pragma: no cover
            cmd.extend(["-rebase-branch", rebase_branch])
        if rebase_revision:  # pragma: no cover
            cmd.extend(["-rebase-revision", rebase_revision])
        cmd.extend([ref])

        try:
            return self._run(*cmd)
        except self.m.step.StepFailure as e:
            if e.retcode == self.NoSuchProjectError.EXIT_CODE:
                raise self.NoSuchProjectError(
                    f"Project {project} is not part of the checkout"
                )
            if e.retcode == self.RebaseError.EXIT_CODE:
                raise self.RebaseError("Failed to rebase")
            raise

    def override(
        self, project: str, remote: str, new_revision: str = "HEAD"
    ) -> step_data.StepData:
        """Overrides a given project entry with a new revision.

        Args:
          project (str): name of the project.
          remote (str): URL to the remote repository.
          new_revision (str or None): new revision to override the project's current.
        """
        cmd = ["override", "-revision", new_revision, project, remote]
        return self._run(*cmd)

    def resolve(
        self,
        manifests: Sequence[str | config_types.Path] | None,
        local_manifest: bool = False,
        enable_project_lock: bool = False,
        enable_package_lock: bool = True,
        output: config_types.Path | None = None,
        step_test_data: str | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Generate jiri lockfile in json format for <manifest ...>.

            If no manifest provided, jiri will use .jiri_manifest by default.

        Args:
          manifests (seq of str): manifests to generate a lock file for.
          local_manifest (bool): whether to use local manifest.
          enable_project_lock (bool): whether to generate locks for projects.
          enable_package_lock (bool): whether to generate locks for packages.
          output (Path): path to the generated lockfile.
          step_test_data (str): test data for the stdout of this command.
          kwargs (dict): Passed through to _run.
        """
        cmd = [
            "resolve",
            f"-local-manifest={local_manifest!r}",
            f"-enable-project-lock={enable_project_lock!r}",
            f"-enable-package-lock={enable_package_lock!r}",
        ]
        if output:
            cmd.extend(["-output", output])
        if manifests:
            cmd.extend(manifests)
        kwargs.setdefault("timeout", self.RESOLVE_TIMEOUT)
        step_result = self._run(
            *cmd,
            stdout=self.m.raw_io.output_text(),
            step_test_data=lambda: self.m.raw_io.test_api.stream_output_text(
                step_test_data
            ),
            **kwargs,
        )
        step_result.presentation.logs["output"] = step_result.stdout.split("\n")
        return step_result

    def snapshot(
        self,
        snapshot_file: config_types.Path,
        test_data: str | None = None,
        cipd: bool = False,
        **kwargs: Any,
    ) -> dict[str, config_types.Path]:
        """Generates snapshot that captures the current project state in a manifest.

        Args:
          snapshot_file (Path): Required output path for the snapshot file.
          cipd (bool): Whether to generate additional cipd ensure and version snapshots.

        Returns:
          A dict mapping file name to snapshot, package ensure and version files.
            "snapshot": location of snapshot file.
            "ensure": external package ensure file.
            "version": external package version file.
            "internal_ensure": internal package ensure file.
            "internal_version": internal package version file.
        """
        cmd = ["snapshot"]
        if cipd:
            cmd.append("-cipd")
        cmd.append(self.m.raw_io.output_text(name="snapshot", leak_to=snapshot_file))
        if test_data is None:
            test_data = self.test_api.example_snapshot
        self._run(
            *cmd, step_test_data=lambda: self.test_api.snapshot(test_data), **kwargs
        )
        snapshot_files = {"snapshot": snapshot_file}
        if cipd:
            dirname = snapshot_file.parent
            basename = snapshot_file.name
            snapshot_files["ensure"] = dirname / (basename + ".ensure")
            snapshot_files["version"] = dirname / (basename + ".version")
            snapshot_files["internal_ensure"] = dirname.joinpath(
                basename + "_internal.ensure"
            )
            snapshot_files["internal_version"] = dirname.joinpath(
                basename + "_internal.version"
            )

        return snapshot_files

    def snapshot_diff(
        self,
        snapshot_1: config_types.Path | str,
        snapshot_2: config_types.Path | str,
        test_data: dict[str, Any] | None = None,
        output_file: config_types.Path | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Generates snapshot diff file between two snapshots.

        Args:
          snapshot_1 (Path): File or url containing snapshot.
          snapshot_2 (Path): File or url containing snapshot.
          output_file (Path): Optional output path for the json diff file.

        Returns:
          Python dict of the snapshot diff between two snapshots in json format.
          Max CLs returned for a project is controlled by flag max-cls and is 5
          by default.
        """
        cmd = [
            "diff",
            snapshot_1,
            snapshot_2,
        ]
        if test_data is None:
            test_data = self.test_api.example_snapshot_diff
        step = self._run(
            *cmd,
            stdout=self.m.json.output(name="snapshot diff", leak_to=output_file),
            step_test_data=lambda: self.test_api.snapshot_diff(test_data),
            **kwargs,
        )
        return step.stdout

    def source_manifest(
        self,
        output_file: config_types.Path | None = None,
        test_data: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Generates a source manifest JSON file.

        Args:
          output_file (Path): Optional output path for the source manifest.

        Returns:
          The contents of the source manifest as a Python dictionary.
        """
        cmd = [
            "source-manifest",
            self.m.json.output(name="source manifest", leak_to=output_file),
        ]
        if test_data is None:
            test_data = self.test_api.example_source_manifest
        step = self._run(
            *cmd,
            step_test_data=lambda: self.test_api.source_manifest(test_data),
            **kwargs,
        )
        return step.json.output

    def read_manifest_element(
        self,
        manifest: str | config_types.Path,
        element_type: str,
        element_name: str,
        name: str | None = None,
        **kwargs: Any,
    ) -> dict[str, str]:
        """Reads information about a <project> or <package> from a manifest file.

        Args:
          manifest (str or Path): Path to the manifest file.
          element_type (str): One of 'project' or 'package'.
          element_name (str): The name of the element.
          name (str): The name of the step.
          kwargs (dict): Passed through to _run.

        Returns:
          A dict containing the project fields.  Any fields that are missing or have
          empty values are omitted from the dict.  Examples:

              # Read remote attribute of the returned project
              print(project['remote']) # https://fuchsia.googlesource.com/my_project

              # Check whether remote attribute was present and non-empty.
              if 'remote' in project:
                  ...
        """
        if element_type == "project":
            # This is a dict that becomes a Go template string when dumped to a
            # string. we format the template as JSON to make it easy to parse
            # into a dict. The template contains the fields in a manifest
            # <project>. See //jiri/project/manifest.go for the original
            # definition.
            template_json = {
                "gerrithost": "{{.GerritHost}}",
                "githooks": "{{.GitHooks}}",
                "historydepth": "{{.HistoryDepth}}",
                "name": "{{.Name}}",
                "path": "{{.Path}}",
                "remote": "{{.Remote}}",
                "revision": "{{.Revision}}",
            }
        elif element_type == "package":
            template_json = {
                "name": "{{.Name}}",
                "version": "{{.Version}}",
                "path": "{{.Path}}",
                "internal": "{{.Internal}}",
                "attributes": "{{.Attributes}}",
                "platforms": "{{.Platforms}}",
            }
        else:
            assert element_type == "import"
            template_json = {
                "manifest": "{{.Manifest}}",
                "name": "{{.Name}}",
                "remote": "{{.Remote}}",
                "revision": "{{.Revision}}",
                "root": "{{.Root}}",
            }

        if not name:
            name = f"read manifest for {element_name}"
        kwargs.setdefault("timeout", self.MANIFEST_OPERATION_TIMEOUT)
        kwargs.setdefault(
            "step_test_data", lambda: self.m.json.test_api.output_stream({})
        )
        element_json = self._run(
            "manifest",
            "-element",
            element_name,
            "-template",
            self.m.json.dumps(template_json, indent=2),
            manifest,
            name=name,
            stdout=self.m.json.output(),
            **kwargs,
        ).stdout

        # Strip whitespace from any attribute values and discard empty values.
        return {k: v.strip() for k, v in element_json.items() if v.strip()}

    def project_pins(
        self,
        checkout_root: config_types.Path,
        step_name: str = "resolve project pins",
    ) -> dict[str, Project]:
        """Returns projects in `checkout_root` keyed by name, with parent pin metadata.

        Raises `InfraFailure` if multiple projects share the same name.
        """
        with self.m.context(cwd=checkout_root, infra_steps=True):
            jiri_projects = self.project(
                name=step_name,
                list_remote=True,
                test_data=self._default_project_pins(checkout_root),
            ).json.output

        projects: dict[str, Project] = {}
        for entry in jiri_projects:
            name = entry["name"]
            if name in projects:
                raise self.m.step.InfraFailure(
                    f"duplicate Jiri project name {name!r}: "
                    f"{projects[name].remote} and {entry['remote']}"
                )
            parent = entry.get("imported_by") or None
            import_manifest = entry.get("import_manifest", "")
            pin = (
                ManifestPin(
                    parent=parent,
                    manifest=self.m.path.cast_to_path(
                        import_manifest or entry["manifest"]
                    ),
                    is_import=bool(import_manifest),
                )
                if parent
                else None
            )
            projects[name] = Project(
                name=name,
                path=self.m.path.cast_to_path(entry["path"]),
                remote=entry["remote"],
                revision=entry["revision"],
                gerrit_host=entry.get("gerrithost", ""),
                pin=pin,
            )
        return projects

    def update_pin(
        self,
        project: Project,
        revision: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Updates `project`'s revision pin in its parent project's manifest."""
        if project.pin is None:
            raise ValueError(f"project {project.name!r} has no parent manifest pin")
        with self.m.context(
            cwd=self.m.context.cwd or self.m.path.dirname(project.pin.manifest)
        ):
            return self.edit_manifest(
                manifest=project.pin.manifest,
                imports={project.name: revision} if project.pin.is_import else None,
                projects=None if project.pin.is_import else {project.name: revision},
                **kwargs,
            )

    def _default_project_pins(
        self, checkout_root: config_types.Path
    ) -> list[dict[str, Any]]:
        return [
            {
                "name": "fuchsia",
                "path": str(checkout_root),
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "fuchsia_rev",
                "manifest": str(checkout_root / "manifests" / "platform"),
                "import_manifest": str(
                    checkout_root / "integration" / "fuchsia" / "stem"
                ),
                "imported_by": "integration",
                "gerrithost": "https://fuchsia-review.googlesource.com",
            },
            {
                "name": "integration",
                "path": str(checkout_root / "integration"),
                "remote": "sso://fuchsia/integration",
                "revision": "integration_rev",
                "manifest": str(checkout_root / "integration" / "fuchsia" / "minimal"),
                "import_manifest": str(checkout_root / ".jiri_manifest"),
                "gerrithost": "https://fuchsia-review.googlesource.com",
            },
        ]

    @property
    def runhooks_env(self) -> dict[str, str | config_types.Path]:
        """Returns env so Jiri hooks can behave differently in infrastructure.

        See http://fxb/59015 for why $HOME is overridden.
        """
        assert self.m.context.cwd
        return {
            "HOME": self.m.context.cwd,
            "INFRA_RECIPES": "1",
        }

    def _run(self, *args: Any, **kwargs: Any) -> step_data.StepData:
        """Return a jiri command step."""
        subcommand = args[0]  # E.g., 'init' or 'update'
        full_cmd = [
            self.jiri,
            "-vv",
            "-time",
            # Dump timing stats to a separate file to avoid polluting the main
            # stderr log.
            "-timefile",
            self.m.raw_io.output_text(name="timing_stats", add_output_log=True),
            f"-j={int(self.m.platform.cpu_count)}",
        ] + list(args)

        name = kwargs.pop("name", "jiri " + subcommand)
        try:
            return self.m.step(
                name,
                full_cmd,
                stderr=self.m.raw_io.output_text(name="stderr", add_output_log=True),
                **kwargs,
            )
        except self.m.step.StepFailure as e:
            step = self.m.step.active_result
            # Capture Jiri's stderr output to provide a detailed, actionable
            # error message in the build summary, truncating if necessary to
            # avoid exceeding Buildbucket limits.
            if step.stderr:
                lines = step.stderr.splitlines()
                if len(lines) > 25:
                    lines = ["... [truncated] ..."] + lines[-25:]
                e.reason += ":\n\n```\n%s\n```" % "\n".join(lines)
            raise e
