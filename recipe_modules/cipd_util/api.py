# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# TODO: fxbug.dev/332707272 - Use dict[], list[], |, etc. instead of these.
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, cast

from recipe_engine import config_types, recipe_api

from PB.recipe_modules.fuchsia.cipd_util.upload_manifest import CIPDUploadManifest

from RECIPE_MODULES.recipe_engine.cipd.api import InstallMode, Metadata
from RECIPE_MODULES.recipe_engine.file.api import SymlinkTree

if TYPE_CHECKING:
    from . import DEPS


class HardlinkTree(SymlinkTree):
    """A representation of a tree of hardlinked files.

    This tree differs from the SymlinkTree in the resource passed to it.
    See CIPDUtilApi.hardlink_tree for the public constructor.
    """


class CIPDUtilApi(recipe_api.RecipeApi):
    """Utilities for interacting with CIPD."""

    m: DEPS

    @property
    def platform_name(self) -> str:
        """Returns CIPD's name for the current platform.

        This is the value that the CIPD CLI will substitute for ${platform}
        in any package names that it sees.
        """
        os = self.m.platform.name.replace("win", "windows")
        arch = {"intel": {32: "386", 64: "amd64"}, "arm": {32: "armv6", 64: "arm64"}}[
            self.m.platform.arch
        ][self.m.platform.bits]
        return f"{os}-{arch}"

    def is_package_up_to_date(
        self,
        pkg_name: str,
        search_tag: Mapping[str, str],
        step_name: str = "check package up-to-date",
    ) -> bool:
        """Checks if a CIPD package matching the given search_tag already exists.

        This can be called before expensive build steps to skip redundant
        compilation when a package for the target revision is already published.

        Note that this is a pure CIPD query method and does not support dry-run
        short-circuiting on tryjobs (`is_dev_or_try`). If a recipe author needs
        to keep a baking delay while forcing a re-compilation of an already
        published commit on a tryjob, the calling recipe should support a
        property such as `force_build=True` to bypass calling this check.

        Args:
            pkg_name: The CIPD package name to check (can contain ${platform}).
            search_tag: Dictionary of tags (key -> value) to search for.
            step_name: Name of the step nest.

        Returns:
            True if CIPD instances matching all tags in search_tag already exist,
            False otherwise.
        """
        assert search_tag, "search_tag must not be empty"
        if not pkg_name:
            return False

        with self.m.step.nest(step_name):
            common_instance_ids: set[str] | None = None
            for search_tag_key, search_tag_value in search_tag.items():
                assert search_tag_value, (
                    f"value for search tag {search_tag_key!r} is unset: {search_tag_value!r}"
                )
                cipd_pins = self.m.cipd.search(
                    pkg_name,
                    f"{search_tag_key}:{search_tag_value}",
                    test_instances=[],
                )
                current_ids = {pin.instance_id for pin in cipd_pins}
                if common_instance_ids is None:
                    common_instance_ids = current_ids
                else:
                    common_instance_ids &= current_ids

                if not common_instance_ids:
                    return False

            self.m.step.empty("package is up-to-date")
            return True

    def upload_package(
        self,
        pkg_name: str,
        pkg_root: config_types.Path,
        search_tag: dict[str, str],
        pkg_paths: list[config_types.Path] | None = None,
        repository: str | None = None,
        install_mode: InstallMode | None = "copy",
        refs: Sequence[str] = ("latest",),
        metadata: Sequence[tuple[str, str] | Metadata] | None = None,
        add_version_file: bool = True,
        name: str | None = None,
        step_name: str = "cipd",
        verification_timeout: str | None = None,
        fail_if_exists: bool = False,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Creates and uploads a CIPD package containing the tool at pkg_dir.

        The tool is published to CIPD under the path pkg_name.

        Args:
            pkg_name: The CIPD package to publish to.
            pkg_root: The absolute path to the parent directory of the package.
            search_tag: The tags to search for the CIPD pin with. This should contain
                at least one element and one of the elements needs to be either
                `git_revision` or `version`. Multiple tags are evaluated using
                disjunctive (OR) short-circuiting: each tag is queried in order, and
                as soon as any tag matches an existing CIPD package, that pin is
                returned and the upload is skipped.
            pkg_paths: A list of Path objects which specify the paths to directories
                or files to upload. Defaults to [pkg_root].
            repository: The git repository where code for the package lives.
            install_mode: The install mode for the package.
            refs: Refs to set on the package.
            metadata: Metadata to add to the package.
            add_version_file (bool): Include a .cipd_version file in the package.
            name: Logical name of the package. Defaults to second-to-last
                part of pkg_name.
            step_name: Name of the step.
            verification_timeout: Passed through to self.m.cipd.register().
            fail_if_exists: Fails the build if a package already exists in CIPD
                with this tag.
            tags: The tags to be registered for the CIPD Pin. CIPD will not check their
                uniqueness.

        Returns:
            The CIPDApi.Pin instance_id.
        """
        pkg_paths = pkg_paths or [pkg_root]

        with self.m.step.nest(step_name) as presentation:
            dry_run = self.m.buildbucket_util.is_dev_or_try or not pkg_name
            if dry_run:
                presentation.step_text = "dry run"
                pkg_name = pkg_name or "experimental/fuchsia/cipd-util-test/${platform}"

            pkg_def = self.m.cipd.PackageDefinition(
                package_name=pkg_name, package_root=pkg_root, install_mode=install_mode
            )

            # Mock the existence of the package root directory so `isdir()` will
            # return True.
            self.m.path.mock_add_directory(pkg_root)
            for path in pkg_paths:
                if self.m.path.isdir(path):
                    pkg_def.add_dir(path)
                else:
                    pkg_def.add_file(path)

            if not name:
                # E.g., "fuchsia/go/linux-amd64" -> "go".
                name = str(pkg_name.split("/")[-2])
            if add_version_file:
                pkg_def.add_version_file(f".versions/{name}.cipd_version")

            pkg_path = self.m.path.mkdtemp("cipd-util-build") / f"{name}.pkg"
            cipd_pin = self.m.cipd.build_from_pkg(pkg_def, pkg_path)

            if dry_run:
                return cipd_pin.instance_id

            assert len(search_tag) >= 1, (
                "search_tag must contain at least one (key: value) pair to search for."
            )
            for search_tag_key, search_tag_value in search_tag.items():
                assert search_tag_value, (
                    f"value for search tag {search_tag_key!r} is unset: {search_tag_value!r}"
                )
                cipd_pins = self.m.cipd.search(
                    pkg_name,
                    f"{search_tag_key}:{search_tag_value}",
                    test_instances=[],
                )
                if cipd_pins:
                    if fail_if_exists:
                        raise self.m.step.StepFailure(
                            "Package already exists %s: %s"
                            % (search_tag_key, search_tag_value)
                        )
                    self.m.step.empty("package is up-to-date")
                    assert len(cipd_pins) == 1, f"{pkg_name} has too many pins"
                    return cipd_pins[0].instance_id

            final_tags = {}
            final_tags.update(search_tag)
            if tags:
                final_tags.update(tags)

            final_metadata = []
            if repository:
                final_metadata.append(
                    self.m.cipd.Metadata("git_repository", repository)
                )

            if metadata:
                for metadatum in metadata:
                    if isinstance(metadatum, self.m.cipd.Metadata):
                        final_metadata.append(metadatum)
                    else:
                        key, value = metadatum
                        final_metadata.append(self.m.cipd.Metadata(key, value))

            cipd_pin = self.m.cipd.register(
                package_name=pkg_name,
                package_path=pkg_path,
                refs=refs,
                tags=final_tags,
                metadata=final_metadata,
                verification_timeout=verification_timeout,
            )
            presentation.properties.update(cipd_pin._asdict())
            if search_tag:
                # Return search_tag to output properties so it can be
                # used by builders like goma_toolchain.
                presentation.properties.update(search_tag)

            return cipd_pin.instance_id

    # TODO(https://crbug.com/903435): This will become unnecessary if and when
    # CIPD supports resolving symlinks that point outside the package root.
    def hardlink_tree(self, root: config_types.Path) -> HardlinkTree:
        """Creates a HardlinkTree, given a root directory.

        This is useful for constructing a self-contained tree of files that can
        be uploaded to CIPD, copied from a tree of files that may contain
        symlinks outside the tree root, which the cipd CLI doesn't support.

        Args:
            root: root of a tree of hardlinks.
        """
        # Pass in the file module to include all necessary deps for SymlinkTree
        # which HardlinkTree is a child of.
        return HardlinkTree(
            root,
            cast(recipe_api.RecipeApi, self.m.file.m),
            self.resource("hardlink.py"),
        )

    def upload_from_manifest(
        self,
        cipd_package: str,
        cipd_manifest: CIPDUploadManifest,
        build_dir: config_types.Path,
        repository: str | None,
        git_revision: str,
        upload_to_cipd: bool,
        cas_digests: dict[str, str],
        refs: Sequence[str] = ("latest",),
    ) -> None:
        """Upload files from cipd_manifest to CIPD as cipd_package.

        Args:
            cipd_package: Destination of the CIPD package.
            cipd_manifest: Files to include in the package.
            build_dir: Prefix for the paths in cipd_manifest.
            repository: Remote URL for checkout, used as CIPD metadata.
            git_revision: Commit hash of checkout, used as CIPD search tag.
            upload_to_cipd: Whether to upload to CIPD (alternatively uploads to CAS).
            cas_digests: Output location to put hash from CAS.
            refs: Refs to set on the package.
        """
        staging_dir = self.m.path.mkdtemp("cipd")
        tree = self.hardlink_tree(staging_dir)

        for f in cipd_manifest.files:
            # We should generally not be uploading artifacts from outside the build
            # directory, in order to ensure everything flows through the
            # checkout->build->upload pipeline. So disallow uploading files from
            # outside the build directory.
            #
            # Links to files outside the build directory are still allowed.
            if ".." in f.source.split("/"):
                raise self.m.step.StepFailure(
                    f"CIPD upload file source must within the build directory: {f.source}"
                )
            abs_source = build_dir / f.source

            # For convenience, projects can specify dest="." to upload an entire
            # directory as the contents of the package.
            if f.dest == ".":
                if len(cipd_manifest.files) > 1:  # pragma: no cover
                    raise self.m.step.StepFailure(
                        "Only one CIPD manifest entry is allowed if any entry's destination is '.'"
                    )
                # No need for a tree of symlinks anymore, we can just treat the
                # source directory as the staging directory.
                staging_dir = abs_source
                tree = None
                break

            abs_dest = tree.root / f.dest
            tree.register_link(abs_source, linkname=abs_dest)

        if tree:
            tree.create_links("create hardlinks")

        # Append the release tags to metadata
        metadata = []
        for tag in cipd_manifest.tags:
            metadata.append((tag.key, tag.value))

        if upload_to_cipd:
            self.upload_package(
                cipd_package,
                staging_dir,
                search_tag={"git_revision": git_revision},
                metadata=metadata,
                repository=repository,
                refs=refs,
            )
        else:
            cas_digests[cipd_package] = self.m.cas_util.upload(staging_dir)

    def check_uploader(
        self,
        pkg_names: list[str],
        pkg_version: str,
        allowed_uploaders: Sequence[str] | None = None,
    ) -> None:
        """Verifies that the specified CIPD package versions were uploaded by an
            allowlisted service account.

        Args:
            pkg_names: The CIPD package names (with any platform templates
                already expanded).
            pkg_version: The version string of the CIPD package.
            allowed_uploaders: Allowlisted service account uploaders.

        Raises:
            self.m.step.StepFailure: If `pkg_names` is empty, or if any of the
            packages contain unexpanded CIPD template variables, were not
            uploaded by an allowlisted service account (if defined), or were not
            uploaded by a service account.
        """
        with self.m.step.nest("check package uploader"):
            if not pkg_names:
                msg = "No packages provided to check_uploader."
                self.m.step.empty(
                    "no packages to check"
                ).presentation.step_summary_text = msg
                raise self.m.step.StepFailure(msg)

            for pkg_name in pkg_names:
                with self.m.step.nest(pkg_name):
                    if "${" in pkg_name:
                        msg = (
                            f"Package {pkg_name!r} contains unexpanded template "
                            "variables; expand platform templates before calling "
                            "check_uploader."
                        )
                        self.m.step.empty(
                            "unexpanded package template"
                        ).presentation.step_summary_text = msg
                        raise self.m.step.StepFailure(msg)

                    if pkg_name.startswith("fuchsia/infra/roller-tests/"):
                        self.m.step.empty("ignoring")
                        continue

                    pkg_description = self.m.cipd.describe(pkg_name, pkg_version)
                    pkg_uploader = pkg_description.registered_by.removeprefix("user:")

                    is_allowed = False
                    if allowed_uploaders:
                        for allowed_uploader in allowed_uploaders:
                            if pkg_uploader == allowed_uploader:
                                self.m.step.empty(
                                    "uploaded by allowlisted service account",
                                )
                                is_allowed = True
                                break

                        if not is_allowed:
                            msg = (
                                f"Package {pkg_name} (version {pkg_version}) uploaded by "
                                f"{pkg_uploader}, package needs to be uploaded by "
                                f"({allowed_uploaders})"
                            )

                            self.m.step.empty(
                                "not uploaded by allowlisted service account"
                            ).presentation.step_summary_text = msg
                            raise self.m.step.StepFailure(msg)
                    else:
                        self.m.step.empty("allowlist empty")
                        if not pkg_uploader.endswith(".gserviceaccount.com"):
                            msg = (
                                f"Package {pkg_name} (version {pkg_version}) not "
                                "uploaded by service account."
                            )
                            self.m.step.empty(
                                "uploader not a service account"
                            ).presentation.step_summary_text = msg
                            raise self.m.step.StepFailure(msg)
