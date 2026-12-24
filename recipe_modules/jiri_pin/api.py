# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Shared helpers for updating Jiri manifest pins and matching git submodules."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from recipe_engine import recipe_api

if TYPE_CHECKING:  # pragma: no cover
    from . import DEPS


class JiriPinApi(recipe_api.RecipeApi):
    m: DEPS

    def update_pin(
        self,
        *,
        manifest: str,
        element_type: str,
        element_name: str,
        remote: str,
        new_revision: str,
        update_submodule: bool = False,
        submodule_path: str | None = None,
    ) -> dict[str, Any]:
        """Updates a Jiri manifest pin and optionally its matching git submodule.

        Must be called with cwd set to the repository root containing `manifest`
        (and `.gitmodules` if `update_submodule` is True).

        Returns:
            The parsed JSON output from `jiri edit`.
        """
        projects: dict[str, str] = {}
        imports: dict[str, str] = {}
        if element_type == "project":
            projects[element_name] = new_revision
        elif element_type == "import":
            imports[element_name] = new_revision
        else:  # pragma: no cover
            raise ValueError(f"invalid element_type {element_type!r}")

        changes = self.m.jiri.edit_manifest(
            manifest, projects=projects, imports=imports
        )
        if update_submodule:
            self.update_submodule(
                remote=remote,
                new_revision=new_revision,
                path=submodule_path,
            )
        return changes

    def find_submodule_path(self, *, remote: str, path: str | None = None) -> str:
        """Resolves the unique git submodule path for `remote` (and optional `path`).

        Raises:
            StepFailure: If zero or multiple `.gitmodules` entries match.
        """
        want_remote = self._canonical_url(remote)
        submodules = cast(dict[str, dict[str, str]], self.m.git.list_submodules())
        matching_submodules = [
            (name, info)
            for name, info in submodules.items()
            if self._canonical_url(info["url"]) == want_remote
            and (path is None or info["path"] == path)
        ]
        if not matching_submodules:
            raise self.m.step.StepFailure(
                f"no matching submodule with path={path!r} and remote={remote!r}"
            )
        if len(matching_submodules) != 1:
            names = [name for name, _ in matching_submodules]
            raise self.m.step.StepFailure(
                f"multiple matching submodules for path={path!r} and "
                f"remote={remote!r}: {names}"
            )
        return matching_submodules[0][1]["path"]

    def update_submodule(
        self, *, remote: str, new_revision: str, path: str | None = None
    ) -> str:
        """Updates the git submodule entry corresponding to a Jiri project or import.

        This is a best effort at keeping submodules in fuchsia.git (which are
        used by Code Search) in sync with Jiri manifest state. Manual Jiri rolls
        will still need the submodule-update builder to update the corresponding
        submodule asynchronously in a separate change.

        When `path` is None (for `<import>` elements, which do not specify a
        manifest `path` attribute), the submodule path is resolved from the
        unique `.gitmodules` entry matching `remote`.

        Returns:
            The matched submodule path.
        """
        submodule_path = self.find_submodule_path(remote=remote, path=path)
        self.m.git(
            "update submodule revision",
            "update-index",
            "--cacheinfo",
            f"160000,{new_revision},{submodule_path}",
        )
        return submodule_path

    def _canonical_url(self, url: str) -> str:
        return (
            self.m.sso.sso_to_https(url)
            .replace(".googlesource.com/a/", ".googlesource.com/")
            .rstrip("/")
            .removesuffix(".git")
        )
