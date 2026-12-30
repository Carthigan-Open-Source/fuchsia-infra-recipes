# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import functools
import re
from collections.abc import Callable, Container, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlparse

from google.protobuf import struct_pb2

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.go.chromium.org.luci.resultdb.proto.v1 import (
    common as resultdb_common_pb2,
    invocation as invocation_pb2,
)
from PB.recipe_modules.fuchsia.checkout.properties import InputProperties

if TYPE_CHECKING:  # pragma: no cover
    from PB.recipes.fuchsia.fuchsia.spec import Fuchsia

    from RECIPE_MODULES.fuchsia.release.api import ReleaseVersion

    from . import DEPS

# Set as an output property and consumed by other recipes code and the results
# uploader code in google3.
# It's a monotonic integer that corresponds to integration revisions so we
# can stuff our results into systems that expect Piper changelist numbers.
REVISION_COUNT_PROPERTY = "integration-revision-count"

# Set as an output property and consumed by the
# go/cq-incremental-builder-monitor_dev dashboard.
CHECKOUT_FAILED_PROPERTY = "checkout_failed"

# Set as an output property and consumed by the
# go/cq-incremental-builder-monitor dashboard as well as other incremental
# build dashboards.
CACHED_REVISION_PROPERTY = "cached_revision"

# By default, attempt patching GerritChanges which map to these projects, but
# skip if it fails since they may not be valid projects to patch into standard
# Fuchsia checkouts.
ALLOW_SKIP_PATCH_PROJECTS = ("infra/recipes",)

# ResultDB and LUCI Analysis reject Sources with more than this many
# changelists.
MAX_RESULTDB_CHANGELISTS = 10

# Gerrit hosts that ResultDB and LUCI Analysis accept in changelists.
_RESULTDB_GERRIT_HOST_RE = re.compile(r"^[a-z0-9][a-z0-9-]*-review\.googlesource\.com$")

# Uploaders and approvers from these domains are trusted for Depends-on changes.
_TRUSTED_DOMAINS = (
    "google.com",
    "fuchsia-infra.iam.gserviceaccount.com",
    "fuchsia-internal-service-accts.iam.gserviceaccount.com",
    "fuchsia-service-accounts.iam.gserviceaccount.com",
    "luci-project-accounts.iam.gserviceaccount.com",
)


@dataclasses.dataclass(frozen=True)
class _PackageOverrideAction:
    package: str
    dest_dir: config_types.Path
    rel_path: str
    cas_digest: str
    exclusive_dir: bool


def _packages_at_or_under_dest(
    dest_real: str,
    packages_by_dest: Mapping[str, set[str]],
    sep: str,
) -> set[str]:
    """Returns all active packages installed at or beneath dest_real."""
    prefix = f"{dest_real}{sep}"
    result: set[str] = set()
    for other_dest, pkgs in packages_by_dest.items():
        if other_dest == dest_real or other_dest.startswith(prefix):
            result.update(pkgs)
    return result


def _is_trusted_email(email: str | None) -> bool:
    user, sep, domain = (email or "").rpartition("@")
    return bool(user and sep) and domain.lower() in _TRUSTED_DOMAINS


@dataclasses.dataclass(frozen=True)
class _PatchKey:
    """Uniquely identifies a Gerrit patch across hosts."""

    host: str
    ref: str


@dataclasses.dataclass(frozen=True)
class _GerritChange:
    """ResultDB changelist fields for a Gerrit change revision."""

    host: str
    project: str
    change: int
    patchset: int


@dataclasses.dataclass(frozen=True)
class _PatchGerritChanges:
    """Gerrit changes applied to a checkout by a single patch."""

    change: _GerritChange | None = None
    unsubmitted_parents: tuple[_GerritChange, ...] = ()
    parents_complete: bool = True


class CheckoutResults:
    """Represents the results of a Jiri workspace checkout.

    This class is not specific to Fuchsia checkouts; any data that's specific to
    checking out Fuchsia should go in `FuchsiaCheckoutResults`.
    """

    def __init__(
        self,
        api: DEPS,
        recipe_unit_testing_enabled: bool,
        root_dir: config_types.Path,
        project: str | None,
        remote: str,
        base_manifest_revision: str,
        project_base_revisions: dict[str, str] | None = None,
        cache_enabled: bool = False,
        cache_type: str | None = None,
        cache_commit_distance: int | None = None,
        patched_changes: Sequence[_GerritChange] = (),
        patched_changes_complete: bool = True,
    ) -> None:
        self._api = api
        self._recipe_unit_testing_enabled = recipe_unit_testing_enabled
        self._root_dir = root_dir
        self._project = project
        self._remote = remote
        self._project_base_revisions = project_base_revisions
        self._base_manifest_revision = base_manifest_revision
        self._cache_enabled = cache_enabled
        self._changed_files_cache = None
        self._cache_type = cache_type
        self._cache_commit_distance = cache_commit_distance
        # Gerrit changes applied to the checkout in addition to the triggering
        # change, e.g. unsubmitted parent changes and `Depends-on` changes.
        self._patched_changes = list(patched_changes)
        # False if some applied changes couldn't be identified, e.g. parent
        # changes that aren't visible to the build.
        self._patched_changes_complete = patched_changes_complete

    @property
    def cache_type(self) -> str | None:
        """The classification of cache used for this checkout."""
        return self._cache_type

    @property
    def cache_commit_distance(self) -> int | None:
        """The number of commits between the cached revision and target revision."""
        return self._cache_commit_distance

    @property
    def root_dir(self) -> config_types.Path:
        """The path to the root directory of the jiri checkout."""
        return self._root_dir

    @property
    def remote(self) -> str:
        return self._remote

    def project(self, project_name: str, **kwargs: Any) -> dict[str, Any]:
        return self._api.checkout.project(
            project_name, checkout_root=self.root_dir, **kwargs
        )

    def project_path(self, project_name: str, **kwargs: Any) -> config_types.Path:
        metadata = self.project(project_name, **kwargs)
        return self._api.path.cast_to_path(metadata["path"])

    def list_files(self, **kwargs: Any) -> list[config_types.Path]:
        """Returns a list of paths across the checkout.

        Args:
            **kwargs (dict): Passed through to `api.git.ls_files()`.

        Returns:
            List of Paths.
        """
        all_paths = []
        with self._api.step.nest("list files"):
            projects = self._api.jiri.project(
                test_data=[
                    {
                        "name": "project",
                        "path": self._api.path.abspath(self._root_dir),
                    }
                ],
            ).json.output
            for project in projects:
                project_path = self._api.path.cast_to_path(project["path"])
                with self._api.context(cwd=project_path):
                    result = self._api.git.ls_files(step_name=project["name"], **kwargs)
                    files = result.stdout.strip("\n").split("\n")
                    all_paths += [project_path / f for f in files]
        return all_paths

    def changed_files(
        self,
        test_data: Sequence[str] = ("foo.cc", "bar.cc"),
        base: str | None = None,
    ) -> list[config_types.Path]:
        """Returns a list of absolute paths that were changed.

        Checks the git repo specified in buildbucket_input.gerrit_changes[0].

        Args:
            test_data (seq(str)): Mock list of changed files.
            base (str): Optional base revision to compare against. Defaults to
                the value of JIRI_HEAD before the patches were applied.

        Returns:
            Empty list if input gerrit_changes is empty or if the build is
            triggered by a change to a repo that's not included in the checkout.
            List of Paths otherwise.
        """
        if not self._project_base_revisions:
            return []

        cache_key = (base,)
        if not self._changed_files_cache or cache_key != self._changed_files_cache[0]:
            changed_files = []

            with self._api.step.nest("get changed files"):
                for project, base_revision in self._project_base_revisions.items():
                    repo_path = self.project_path(
                        project,
                        test_data=[
                            {
                                "name": project,
                                "path": (
                                    self._api.path.abspath(self._root_dir)
                                    if project == "project"
                                    else self._api.path.abspath(
                                        self._root_dir / project
                                    )
                                ),
                            }
                        ],
                    )
                    with self._api.context(cwd=repo_path):
                        changed_files.extend(
                            repo_path / f
                            for f in self._api.git.get_changed_files(
                                test_data=test_data, base=base or base_revision
                            )
                        )
                # We only expect this function to be called with one key per build, so
                # keeping a cache of one element should be sufficient, while still
                # being correct in case it is called with different keys.
                self._changed_files_cache = (cache_key, changed_files)
        return self._changed_files_cache[1]

    def check_clean(self) -> None:
        # Skip clean check on Mac because case-insensitive filesystems cause
        # spurious check clean failures for certain edge cases. Context:
        # http://b/442754664.
        # TODO(olivernewman): Delete this clause after Mac support for building
        # fuchsia is dropped.
        if self._api.platform.is_mac:
            return  # pragma: no cover
        # Wrap the check-clean step in an incremental cache guard so the cache
        # gets cleared if the checkout is dirty. Otherwise dirty checkouts could
        # persist in the cache and break the clean check on subsequent builds as
        # well.
        with (
            self._api.checkout._incremental_cache_ctx(self._cache_enabled),
            self._api.context(cwd=self._root_dir),
        ):
            self._api.jiri.check_clean()

    def sync_local_manifests(self, fetch_packages: bool = True) -> None:
        """Sync projects and CIPD packages using local manifests in patched projects."""
        local_manifest_projects = sorted(self._project_base_revisions or ())
        with (
            self._api.checkout._incremental_cache_ctx(self._cache_enabled),
            self._api.context(cwd=self._root_dir, infra_steps=True),
        ):
            # Do another update (with `local_manifest_projects`) after local
            # manifest changes (e.g. applying or unapplying patches) to ensure
            # we respect any manifests that are modified locally.
            if local_manifest_projects:
                self._api.jiri.update(
                    gc=True,
                    local_manifest_projects=local_manifest_projects,
                    run_hooks=False,
                    fetch_packages=False,
                )

            # Run hooks and fetch CIPD packages separately from `jiri update` to
            # get timing information. We want to fetch packages only *after* any
            # gerrit changes have been patched in (or unapplied). If we fetched
            # packages *before* patching in a change to the manifest
            # repository, then we'd need to run hooks again afterward to honor
            # the contents of the patch, and might end up overwriting old
            # versions of CIPD packages that were downloaded prior to patching.
            # So it's more efficient to only fetch packages once at the very end.
            if fetch_packages:
                package_overrides = self._api.checkout._read_package_overrides(
                    self._root_dir
                )
                override_actions: list[_PackageOverrideAction] = []
                packages_to_skip: list[str] = []
                if package_overrides:
                    override_actions, packages_to_skip = (
                        self._api.checkout._resolve_package_overrides(
                            self._root_dir, package_overrides
                        )
                    )
                if override_actions:
                    # Fetch non-overridden packages and prune any cached
                    # `.jiri_cache_hash` directories first, then unpack
                    # overrides before running hooks (`-fetch-packages=false`)
                    # so hooks see the overridden prebuilts and Jiri's
                    # obsolete-prebuilt GC does not walk or delete them.
                    self._api.jiri.fetch_packages(
                        local_manifest_projects=local_manifest_projects,
                        packages_to_skip=packages_to_skip,
                        timeout_mins=100,
                    )
                    self._api.checkout._apply_package_overrides(override_actions)
                self._api.jiri.run_hooks(
                    # Respect manifests in the project being patched, to ensure
                    # we respect manifest changes even in recursively imported
                    # projects.
                    local_manifest_projects=local_manifest_projects,
                    fetch_packages=not override_actions,
                    # TODO(olivernewman): Make Jiri have a higher default
                    # instead of overriding this here. This is actually to
                    # configure the package-fetching timeout, which Jiri
                    # computes to be 5x the hook timeout.
                    hook_timeout_secs=(100 * 60) // 5,
                )


class FuchsiaCheckoutResults(CheckoutResults):
    """Represents a Fuchsia source checkout."""

    def __init__(
        self,
        snapshot_file: config_types.Path,
        release_branch: str | None,
        release_version: ReleaseVersion | None,
        clang_toolchain_dir: config_types.Path | str = "",
        gcc_toolchain_dir: config_types.Path | str = "",
        qemu_dir: config_types.Path | str = "",
        rust_toolchain_dir: config_types.Path | str = "",
        pgo_profile_path: config_types.Path | str = "",
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._snapshot_file = snapshot_file
        self._release_branch = release_branch
        self._release_version = release_version
        self._clang_toolchain_dir = clang_toolchain_dir
        self._gcc_toolchain_dir = gcc_toolchain_dir
        self._qemu_dir = qemu_dir
        self._rust_toolchain_dir = rust_toolchain_dir
        self._pgo_profile_path = pgo_profile_path

    @property
    def snapshot_file(self) -> config_types.Path:
        """The path to the jiri snapshot file."""
        return self._snapshot_file

    @property
    def release_branch(self) -> str | None:
        """Release branch corresponding to checkout if applicable, otherwise None."""
        return self._release_branch

    @property
    def release_version(self) -> ReleaseVersion | None:
        """Release version of checkout if applicable, otherwise None.

        Returns a release.ReleaseVersion object.
        """
        return self._release_version

    @property
    def clang_toolchain_dir(self) -> config_types.Path | str:
        return self._clang_toolchain_dir

    @clang_toolchain_dir.setter
    def clang_toolchain_dir(self, value: config_types.Path | str) -> None:
        self._clang_toolchain_dir = value

    @property
    def gcc_toolchain_dir(self) -> config_types.Path | str:
        return self._gcc_toolchain_dir

    @property
    def qemu_dir(self) -> config_types.Path | str:
        return self._qemu_dir

    @property
    def rust_toolchain_dir(self) -> config_types.Path | str:
        return self._rust_toolchain_dir

    @property
    def pgo_profile_path(self) -> config_types.Path | str:
        return self._pgo_profile_path

    @pgo_profile_path.setter
    def pgo_profile_path(self, value: config_types.Path | str) -> None:
        self._pgo_profile_path = value

    @property
    def integration_base_revision(self) -> str:
        """Returns the base revision of the integration repo on top of which any
        patches were applied.
        """
        return self._base_manifest_revision

    @property
    def contains_integration_patch(self) -> bool:
        """Returns whether we're testing an integration change."""
        changes = self._api.buildbucket.build.input.gerrit_changes
        return bool(
            changes
            and self._api.checkout.is_integration_project(changes[0].project)
            and self._api.checkout.is_integration_project(self._project)
        )

    @functools.cached_property
    def resultdb_sources(self) -> resultdb_common_pb2.Sources:
        url = urlparse(self._api.sso.sso_to_https(self.remote))

        build = self._api.buildbucket.build
        # Note that the triggering commit won't always be integration.git.
        commit = build.input.gitiles_commit

        # Read commit message to check for Cr-Commit-Position footer.
        with self._api.context(cwd=self._root_dir / "integration"):
            message = self._api.git.get_commit_message(
                commit=self.integration_base_revision
            )

        footer_value = self._api.git.read_commit_footer(
            message, footer="Cr-Commit-Position"
        )
        position = self._integration_revision_count
        # Even if the triggering commit isn't in the integration repo,
        # the ref should always match the integration ref.
        # However, if the Cr-Commit-Position footer is set, use that instead to
        # ensure we get "refs/heads/main" when appropriate, instead of
        # "refs/heads/master" (the default for builds triggered using "bb add"),
        # to avoid confusing LUCI Analysis (see b/530231392).
        ref = commit.ref
        if footer_value:
            try:
                ref, position = self._api.commit_position.parse(footer_value)
            except ValueError:
                # Fallback if parsing fails
                pass

        changelists = [
            resultdb_common_pb2.GerritChange(
                host=c.host,
                project=c.project,
                change=c.change,
                patchset=c.patchset,
            )
            for c in build.input.gerrit_changes
        ]
        # Also report the other changes applied to the checkout (unsubmitted
        # parent changes and `Depends-on` changes). Results that test more than
        # one changelist are then ignored by LUCI Analysis test stability
        # analysis, and presubmit test exoneration excludes the results of
        # every listed change, so changes in the same stack can't exonerate
        # each other's failures.
        seen = {
            (self._api.gerrit.normalize_host(c.host.lower()), c.change)
            for c in changelists
        }
        complete = self._patched_changes_complete
        for change in self._patched_changes:
            # ResultDB rejects any invalid host, which would fail the build.
            if not _RESULTDB_GERRIT_HOST_RE.match(change.host):
                complete = False
                continue
            key = (change.host, change.change)
            if key in seen:
                continue
            seen.add(key)
            changelists.append(
                resultdb_common_pb2.GerritChange(
                    host=change.host,
                    project=change.project,
                    change=change.change,
                    patchset=change.patchset,
                )
            )
        if len(changelists) > MAX_RESULTDB_CHANGELISTS:
            complete = False
            # Before sorting, `changelists` has the triggering CL first,
            # followed by applied dependencies and unsubmitted parents in
            # application order. Truncate before sorting so the triggering CL is
            # never dropped behind lower-numbered dependencies or parents;
            # `is_dirty=True` keeps exoneration off regardless of which excess
            # CLs are omitted.
            changelists = changelists[:MAX_RESULTDB_CHANGELISTS]
        # ResultDB stores changelists in this order and rejects a retried
        # update to finalized sources unless it matches exactly.
        changelists.sort(key=lambda c: (c.host, c.project, c.change, c.patchset))

        return resultdb_common_pb2.Sources(
            gitiles_commit=resultdb_common_pb2.GitilesCommit(
                host=url.hostname,
                project=url.path.lstrip("/"),
                ref=ref,
                commit_hash=self.integration_base_revision,
                position=position,
            ),
            changelists=changelists,
            # Dirty sources don't list every change applied to the checkout,
            # which also disables presubmit test exoneration.
            is_dirty=not complete,
        )

    @functools.cached_property
    def _integration_revision_count(self) -> int:
        with self._api.context(cwd=self._root_dir / "integration"):
            return self._api.git.rev_list_count(
                self.integration_base_revision,
                step_name="get integration revision count",
                test_data="1",
            )

    @functools.cached_property
    def corresponding_internal_integration_revision(self) -> str | None:
        """
        For a public integration commit, gets the commit id of the internal integration change
        associated with this revision.

        Returns the corresponding internal commit hash, or None if the GitOrigin-RevId tag is not
        set.
        """
        # We'll need to parse the commit message to get the "GitOrigin-RevId" tag.
        with self._api.context(cwd=self._root_dir / "integration"):
            message = self._api.git.get_commit_message(
                commit=self.integration_base_revision
            )
        # Public integration commits include a "GitOrigin-RevId" tag which
        # indicates the internal integration revision they are based on. The
        # "GitOrigin-RevId" tag is added by Copybara, so grabbing the
        # integration commit id in this way depends on Copybara being the
        # mechanism by which we sync between internal and public integration.
        return self._api.git.read_commit_footer(message, footer="GitOrigin-RevId")

    def _upload_source_manifest(
        self, gcs_bucket: str, namespace: str | None = None
    ) -> None:
        """Upload the jiri source manifest to GCS."""
        assert gcs_bucket
        with self._api.context(cwd=self._root_dir):
            source_manifest = self._api.jiri.source_manifest()
        with self._api.step.nest("upload source manifest"):
            self._api.gsutil.upload_namespaced_file(
                source=self._api.json.input(source_manifest),
                bucket=gcs_bucket,
                subpath="source_manifest.json",
                namespace=namespace,
            )

    def upload_results(self, gcs_bucket: str, namespace: str | None = None) -> None:
        """Upload snapshot to a given GCS bucket."""
        assert gcs_bucket
        with self._api.step.nest("upload checkout results") as presentation:
            self._api.gsutil.upload_namespaced_file(
                source=self.snapshot_file,
                bucket=gcs_bucket,
                subpath=self._api.path.basename(self.snapshot_file),
                namespace=namespace,
            )
            presentation.properties[REVISION_COUNT_PROPERTY] = (
                self._integration_revision_count
            )
            if not self._api.platform.is_mac:
                self._upload_source_manifest(gcs_bucket, namespace=namespace)


# Alias so CheckoutApi methods can reference the class in type annotations
# without colliding with the CheckoutApi.FuchsiaCheckoutResults method.
_FuchsiaCheckoutResults = FuchsiaCheckoutResults


def _nest(func: Callable[..., Any]) -> Callable[..., Any]:
    """Nest function call within "checkout" step.

    Check whether already inside a "checkout" step since some public
    methods in CheckoutApi call other public methods.
    """

    @functools.wraps(func)
    def wrapper(
        self: CheckoutApi, *args: Any, step_name: str = "checkout", **kwargs: Any
    ) -> Any:
        if self._presentation:
            # Nesting was already set up by a parent function call, no need to
            # do anything else.
            return func(self, *args, **kwargs)

        # The various checkout methods should internally categorize each
        # internal step correctly as infra or non-infra. Wrapping the entire
        # call with infra_steps=True would cause each step to be an infra step
        # by default rather than a non-infra step, leading to steps being
        # incorrectly marked as infra failures.
        assert not self.m.context.infra_step, (
            f"api.checkout.{func.__name__}() must not be wrapped with api.context(infra_steps=True)"
        )

        with self.m.step.nest(step_name) as pres:
            self._presentation = pres
            try:
                ret = func(self, *args, **kwargs)
            except:
                pres.properties[CHECKOUT_FAILED_PROPERTY] = True
                raise
            finally:
                self._presentation = None
        return ret

    return wrapper


class CheckoutApi(recipe_api.RecipeApi):
    """An abstraction over how Jiri checkouts are created during Fuchsia CI/CQ
    builds."""

    m: DEPS

    CHECKOUT_INFO_PROPERTY = "checkout_info"
    GOT_REVISION_PROPERTY = "got_revision"
    RESULTDB_SOURCES_PROPERTY = "resultdb_sources"
    REVISION_COUNT_PROPERTY = REVISION_COUNT_PROPERTY
    CACHED_REVISION_PROPERTY = CACHED_REVISION_PROPERTY
    RELEASE_BRANCH_PROPERTY = "release_branch"
    RELEASE_VERSION_PROPERTY = "release_version"

    def __init__(self, props: InputProperties, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._presentation: recipe_api.StepPresentation | None = None
        self._gitiles_commit = None

        if props.gitiles_commit.host:
            self._gitiles_commit = props.gitiles_commit
        self._respect_gitiles_commit_with_gerrit_change = (
            props.respect_gitiles_commit_with_gerrit_change
        )
        self._cherry_pick_patches = props.cherry_pick_patches

        self._clang_toolchain = props.clang_toolchain
        self._clang_toolchain_dir = None
        self._gcc_toolchain = props.gcc_toolchain
        self._gcc_toolchain_dir = None
        self._qemu = props.qemu
        self._qemu_dir = None
        self._rust_toolchain = props.rust_toolchain
        self._rust_toolchain_dir = None
        self._pgo_profile = props.pgo_profile
        self._pgo_profile_path = None

        self._change_details_cache = {}
        self._patch_gerrit_changes: dict[_PatchKey, _PatchGerritChanges] = {}

    def FuchsiaCheckoutResults(self, **kwargs: Any) -> _FuchsiaCheckoutResults:
        """Return a FuchsiaCheckoutResults object.

        Outside this module, should only be used in testing example recipes.
        """
        return FuchsiaCheckoutResults(
            api=self.m,
            recipe_unit_testing_enabled=self._test_data.enabled,
            **kwargs,
        )

    @_nest
    def from_spec(
        self,
        checkout_spec: Fuchsia.Checkout,
        path: config_types.Path | None = None,
        use_shared_cache: bool = False,
        do_not_rebase_patch: bool = False,
        cache_type: str | None = None,
        **kwargs: Any,
    ) -> _FuchsiaCheckoutResults:
        """Initialize a Fuchsia checkout according to a checkout spec.

        Args:
            checkout_spec (infra.fuchsia.Fuchsia.Checkout): Checkout spec
                protobuf.
            **kwargs (dict): Passed through to fuchsia_with_options().
        """
        return self.fuchsia_with_options(
            project=checkout_spec.project,
            manifest=checkout_spec.manifest,
            remote=checkout_spec.remote,
            attributes=checkout_spec.attributes,
            is_release_version=checkout_spec.is_release_version,
            allow_skipping_patch=checkout_spec.allow_skipping_patch,
            rebase_patch=not (checkout_spec.do_not_rebase_patch or do_not_rebase_patch),
            timeout=datetime.timedelta(seconds=checkout_spec.timeout_secs),
            path=path,
            use_shared_cache=use_shared_cache,
            cache_type=cache_type,
            **kwargs,
        )

    @_nest
    def fuchsia_with_options(
        self,
        manifest: str,
        remote: str,
        path: config_types.Path | None = None,
        project: str = "integration",
        is_release_version: bool = False,
        use_incremental_cache: bool = False,
        use_shared_cache: bool = False,
        timeout: datetime.timedelta | None = None,
        cache_type: str | None = None,
        **kwargs: Any,
    ) -> _FuchsiaCheckoutResults:
        """Uses Jiri to check out a Fuchsia project.

        The root of the checkout is returned via FuchsiaCheckoutResults.root_dir.

        Args:
            manifest (str): A path to the manifest in the remote (e.g.
                manifest/minimal).
            remote (str): A URL to the remote repository which Jiri will be
                pointed at.
            project (str): The name that jiri should assign to the project.
            is_release_version (bool): Whether the checkout is a release
                version.
            use_incremental_cache (bool): Whether to reuse a checkout from the
                local checkout cache, necessary when the checkout will be used
                for an incremental build.
            **kwargs (dict): Passed through to with_options().

        Returns:
            A FuchsiaCheckoutResults containing details of the checkout.
        """
        if path is None:
            path = self.m.path.start_dir / "fuchsia"
            if use_incremental_cache:
                path = self.m.path.cache_dir / "incremental"

        if not timeout:
            timeout = datetime.timedelta(minutes=45)

        with self._incremental_cache_ctx(
            use_incremental_cache and not use_shared_cache
        ):
            base_checkout = self.with_options(
                manifest=manifest,
                remote=remote,
                path=path,
                project=project,
                use_incremental_cache=use_incremental_cache,
                use_shared_cache=use_shared_cache,
                timeout=timeout,
                cache_type=cache_type,
                **kwargs,
            )

        with self.m.context(infra_steps=True, cwd=base_checkout.root_dir):
            snapshot_file = self.m.path.cleanup_dir / "jiri_snapshot.xml"
            self.m.jiri.snapshot(snapshot_file)
            # Always log snapshot contents (even if uploading to GCS) to help debug
            # things like tryjob failures during roller-commits.
            self.m.file.read_text("read snapshot", snapshot_file)

            # If using a release version, resolve release version and release
            # branches.
            release_version = release_branch = None
            if is_release_version:
                release_version = self._get_release_version(base_checkout.root_dir)
                release_branch = self._get_release_branch(base_checkout.root_dir)

        checkout = self.FuchsiaCheckoutResults(
            root_dir=base_checkout.root_dir,
            project=project,
            snapshot_file=snapshot_file,
            release_branch=release_branch,
            release_version=release_version,
            remote=remote,
            clang_toolchain_dir=self._clang_toolchain_dir,
            gcc_toolchain_dir=self._gcc_toolchain_dir,
            qemu_dir=self._qemu_dir,
            rust_toolchain_dir=self._rust_toolchain_dir,
            pgo_profile_path=self._pgo_profile_path,
            project_base_revisions=base_checkout._project_base_revisions,
            base_manifest_revision=base_checkout._base_manifest_revision,
            cache_enabled=use_incremental_cache and not use_shared_cache,
            cache_type=base_checkout.cache_type,
            cache_commit_distance=base_checkout.cache_commit_distance,
            patched_changes=base_checkout._patched_changes,
            patched_changes_complete=base_checkout._patched_changes_complete,
        )

        if self.m.resultdb.enabled:
            self.m.resultdb.update_invocation(
                step_name="set resultdb sources",
                source_spec=invocation_pb2.SourceSpec(
                    sources=checkout.resultdb_sources
                ),
                is_source_spec_final=True,
            )

        # Verify the checkout starts in a clean state.
        checkout.check_clean()

        return checkout

    @_nest
    def with_options(
        self,
        remote: str,
        path: config_types.Path | None = None,
        use_shared_cache: bool = False,
        timeout: datetime.timedelta | None = None,
        cache_type: str | None = None,
        **kwargs: Any,
    ) -> CheckoutResults:
        """Wrapper to avoid deeply nesting the function body.

        Only context manager-related logic should go in this function. All
        other logic should go in _with_options().

        Args: see _with_options().
        """
        if path is None:
            path = self.m.path.start_dir.joinpath(self.m.git.remote_alias(remote))
        self.m.file.ensure_directory("ensure checkout dir", path)

        if not timeout:
            timeout = datetime.timedelta(minutes=15)

        with self.m.time.timeout(timeout), self.m.context(infra_steps=True, cwd=path):
            return self._with_options(
                remote=remote,
                path=path,
                use_shared_cache=use_shared_cache,
                cache_type=cache_type,
                **kwargs,
            )

    def _with_options(
        self,
        manifest: str,
        remote: str,
        path: config_types.Path,
        project: str | None = None,
        attributes: Sequence[str] = (),
        build_input: build_pb2.Build.Input | None = None,
        default_ref: str | None = None,
        fetch_packages: bool = True,
        allow_skip_patch_projects: Container[str] = ALLOW_SKIP_PATCH_PROJECTS,
        use_incremental_cache: bool = False,
        use_shared_cache: bool = False,
        allow_skipping_patch: bool = False,
        rebase_patch: bool = True,
        partial: bool = False,
        cache_type: str | None = None,
        base_manifest_revision: str | None = None,
    ) -> CheckoutResults:
        """Initializes and populates a jiri checkout from a remote manifest.

        If a gitiles_commit was provided through the "gitiles_commit" property,
        this will set the buildbucket.build.input's gitiles_commit to the
        gitiles_commit from the property.

        Args:
            manifest (str): Relative path to the manifest in the remote repository.
            remote (str): URL to the remote repository.
            path (Path): The Fuchsia checkout root. If unset, a dedicated
                checkout directory will be created and returned.
            project (str): The name that jiri should assign to the project.
            attributes (seq(str)): A list of jiri manifest attributes; projects or
                packages with matching attributes - otherwise regarded as optional -
                will be downloaded.
            build_input (buildbucket.build_pb2.Build.Input): The input to a buildbucket
                build.
            default_ref (str): The default ref to resolve the base_integration_revision
                to if there's no triggering commit/gerrit change. If None, defaults to main.
            fetch_packages (bool): Whether or not to fetch CIPD packages (and
                run jiri hooks). Running hooks could theoretically be a separate
                parameter but in practice there are no use cases for fetching
                packages without running hooks. And when we want to disable
                both, we generally care more about disabling fetching packages
                since it normally takes the longest time.
            allow_skip_patch_projects (seq(str)): Attempt to patch these
                projects, but skip patching if it fails.
            use_incremental_cache (bool): Whether or not this checkout will be
                used for an incremental build.
            allow_skipping_patch (bool): Whether to ignore patch failures
                resulting from the affected project not existing in the
                checkout.
            rebase_patch (bool): Whether or not to rebase the patch on top of HEAD.
            partial (bool): Whether or not to use a partial clone for the
                checkout.

        Returns: A CheckoutResults object.
        """
        assert manifest, "'manifest' must be set"
        assert remote, "'remote' must be set"
        presentation = self._presentation
        assert presentation is not None

        if path == self.m.path.start_dir:
            # start_dir tends to be a dumping ground, so to keep the checkout
            # clean it's best to use a dedicated directory.
            raise ValueError("checkout must not be rooted at start_dir")

        build_input = build_input or self.m.buildbucket.build.input
        if self._gitiles_commit:
            # Override build input gitiles_commit with gitiles_commit from
            # properties.
            build_input.gitiles_commit.CopyFrom(self._gitiles_commit)

        # The revision of the manifest repository to import. We'll do any
        # patches on top of the checkout determined by this version of the
        # manifest repository.
        # If the base_manifest_revision is manually provided in the properties
        # when using led to run the build, use that revision instead of trying
        # to resolve a new one. An example in which case one might want to set
        # this property is if the manifest repo differs from the gitiles commit
        # repo and you want to test at a specific manifest revision.
        if (
            not base_manifest_revision
            and "base_manifest_revision" in build_input.properties
            and build_input.properties["base_manifest_revision"]
        ):
            base_manifest_revision = str(
                build_input.properties["base_manifest_revision"]
            )
        has_explicit_base_manifest_revision = bool(base_manifest_revision)

        commit = None
        gerrit_change = None
        patches = []  # Details of projects to patch (used in CQ).
        triggering_patch_key = None
        if build_input.gerrit_changes:
            assert len(build_input.gerrit_changes) == 1, (
                "build input contains more than one gerrit_change"
            )
            gerrit_change = build_input.gerrit_changes[0]

            change_details = self._get_change_details(gerrit_change)
            # Re-resolve HEAD rather than using the base commit resolved by
            # recipe_wrapper, even for integration patches, because we want to
            # wait as late as possible to choose a base commit for the checkout.
            # This will make it more likely that we'll catch merge conflicts and
            # other types of collisions between changes.
            #
            # The most notable risk of doing this is that the properties already
            # resolved by recipe_wrapper might come from a different version of
            # the integration repo than the version included in this checkout,
            # which could cause issues if the properties are not
            # forwards-compatible with newer versions of the integration repo
            # (e.g. it references a jiri project that is deleted from the
            # manifests). However, this is extremely rare in practice because
            # since we rarely make changes that simultaneously affect infra and
            # non-infra parts of integration like jiri manifests.
            #
            # Only skip this resolution if we are specifically allowing a
            # Gitiles commit to be combined with a Gerrit change.
            if not base_manifest_revision and not (
                build_input.gitiles_commit.id
                and self._respect_gitiles_commit_with_gerrit_change
            ):
                base_manifest_revision = self._resolve_branch_head(
                    remote,
                    branch=self._resolve_change_branch(build_input, change_details),
                )

            patches.extend(
                self._recursively_collect_dependencies(
                    change_details,
                    gerrit_change.host,
                    patchset=gerrit_change.patchset,
                )
            )
            # Identify the triggering change's patch by its ref rather than its
            # position in `patches`.
            triggering_patch_key = self._patch_key(
                host=gerrit_change.host,
                ref=next(
                    rev["ref"]
                    for rev in change_details["revisions"].values()
                    if rev["_number"] == gerrit_change.patchset
                ),
            )

        # If the Gitiles commit is in the manifest repo and no explicit
        # base_manifest_revision was provided (via argument or property), use it
        # as the base manifest revision.
        if build_input.gitiles_commit.id:
            commit = build_input.gitiles_commit
            is_manifest_commit = self._is_manifest_gitiles_commit(remote, commit)
            if is_manifest_commit and not has_explicit_base_manifest_revision:
                base_manifest_revision = commit.id
            # Fail noisily if someone triggers a build on a commit in a repo
            # other than the root manifest repo, since the commit would be
            # ignored, which would probably be surprising.
            #
            # Don't fail in two cases:
            # 1. The build input contains Gerrit changes. recipe_wrapper
            #    automatically resolves a Gitiles commit based on Gerrit changes,
            #    so if there's a Gitiles commit it may not have been set by a
            #    human.
            # 2. We're running recipe unit tests, since it doesn't matter as much
            #    there and it would make unit tests much more fragile.
            elif (
                not build_input.gerrit_changes and not self._test_data.enabled
            ):  # pragma nocover
                raise self.m.step.StepFailure(
                    "Triggering commit is not the root manifest repository"
                )
        if not base_manifest_revision:
            # If we haven't resolved the base manifest revision by this point,
            # we have neither a triggering commit nor a triggering Gerrit
            # change, so just checkout the manifest repository at HEAD.
            base_manifest_revision = self._resolve_branch_head(
                remote, default_ref or "main"
            )

        cached_revision = ""
        if use_incremental_cache or use_shared_cache:
            assert project is not None
            resolved_revision = self._resolve_cached_revision(project)
            if resolved_revision:
                cached_revision = resolved_revision
                presentation.step_text = "(cache hit)"
                if not cache_type:
                    cache_type = (
                        "local_incremental_hit"
                        if use_incremental_cache
                        else "cache_hit"
                    )
            else:
                presentation.step_text = "(cache miss)"
                if not cache_type:
                    cache_type = "cache_miss"

        # This information is consumed by a variety of incremental builder
        # dashboards.
        presentation.properties[self.CACHED_REVISION_PROPERTY] = cached_revision

        self.m.jiri.init(
            directory=path,
            # When using shared_cache, the git cache lives inside the checkout
            # directory and shares the same lifecycle, so dissociating only
            # wastes time and disk space duplicating objects.
            dissociate=use_incremental_cache and not use_shared_cache,
            attributes=attributes,
            partial=partial,
            use_shared_cache=use_shared_cache,
        )

        self.m.file.read_text("read jiri config", path / ".jiri_root" / "config")

        self.m.jiri.import_manifest(
            manifest,
            remote,
            name=project,
            revision=base_manifest_revision,
            # Always overwrite .jiri_manifest to ensure warm caches (such as
            # persistent disks or Swarming bot caches) don't retain a stale
            # manifest from a prior build.
            overwrite=True,
        )

        # We must clone all projects prior to applying any patches. But we need
        # not run hooks or fetch packages until after all patches are applied,
        # since applying a patch to the manifest repository could update the
        # versions of the packages we need to fetch.
        self.m.jiri.update(
            run_hooks=False,
            fetch_packages=False,
            gc=True,
            # Detach any leftover branches from a previous build during
            # `jiri update`'s ordered operation pass so downward subproject
            # moves happen before parent repo updates.
            detach=use_incremental_cache,
        )

        cache_commit_distance = None
        if cached_revision and base_manifest_revision:
            if cached_revision == base_manifest_revision:
                cache_commit_distance = 0
            else:
                # Both integration and smart-integration are checked out into
                # the `integration/` directory.
                integration_path = path / (
                    "integration"
                    if not project or self.is_integration_project(project)
                    else project
                )
                with self.m.context(cwd=integration_path):
                    try:
                        cache_commit_distance = self.m.git.rev_list_count(
                            cached_revision,
                            base_manifest_revision,
                            step_name="get cache commit distance",
                            test_data="42",
                        )
                    except (self.m.step.StepFailure, ValueError, TypeError):
                        pass

        if cache_commit_distance is not None:
            presentation.properties["cache_commit_distance"] = cache_commit_distance
        if cache_type:
            presentation.properties["cache_type"] = cache_type

        successful_patches = []
        project_base_revisions = {}

        # Gerrit changes applied to the checkout in addition to the triggering
        # change.
        patched_changes = []
        patched_changes_complete = True

        for p in patches:
            assert gerrit_change is not None
            is_triggering_project = p["project"] == gerrit_change.project and (
                self.m.gerrit.normalize_host(p["host"])
                == self.m.gerrit.normalize_host(gerrit_change.host)
            )

            # Failures in pulling down patches and rebasing are likely not
            # infra-related. If we got here, we're already able to talk to Gerrit
            # successfully, so any errors are likely merge conflicts.
            with self.m.context(infra_steps=False):
                try:
                    jiri_patch_project, patch_base_revision = self._apply_patch(
                        p["ref"],
                        p["project"],
                        p["host"],
                        rebase=rebase_patch,
                        already_patched_projects=project_base_revisions,
                    )
                except self.m.jiri.NoSuchProjectError as e:
                    if (
                        allow_skipping_patch
                        or not is_triggering_project
                        # Always allow skipping integration patches to
                        # support running tryjobs on infra config changes
                        # even when the tryjob's checkout doesn't include
                        # the integration repo.
                        or self.is_integration_project(p["project"])
                        or p["project"] in allow_skip_patch_projects
                    ):
                        self.m.step.empty("skipping patch", step_text=str(e))
                        continue
                    # Aside from the integration repo, there isn't a reason to
                    # run tryjobs on repos that aren't included in the checkout.
                    # So we should fail the build to notify the user that the
                    # tryjob will not actually test their change.
                    raise
                project_base_revisions.setdefault(
                    jiri_patch_project, patch_base_revision
                )
                # Emit the revision that we rebased the patch change on top of,
                # which will always be head of the patch's target branch at this
                # moment in time.
                p["base_revision"] = patch_base_revision
                successful_patches.append(p)

                patch_key = self._patch_key(host=p["host"], ref=p["ref"])
                patch_changes = self._patch_gerrit_changes.get(
                    patch_key, _PatchGerritChanges()
                )
                if patch_key != triggering_patch_key:
                    if patch_changes.change:
                        patched_changes.append(patch_changes.change)
                    else:
                        patched_changes_complete = False
                # Cherry-picking applies visible unsubmitted parents as explicit
                # entries in `patches`, so they are recorded above as each one
                # is applied. Rebasing pulls unsubmitted parents implicitly via
                # `jiri patch`, so record them here instead.
                if not self._cherry_pick_patches:
                    patched_changes.extend(patch_changes.unsubmitted_parents)
                    if not patch_changes.parents_complete:
                        patched_changes_complete = False

        # We should only emit metadata for projects that we successfully
        # patched.
        patches = successful_patches

        if use_incremental_cache:
            # If the cache is warm, the previous commit that was tested on the
            # same bot could have caused an untracked file to be written to the
            # checkout via a git hook, new CIPD package, or build system change.
            # If the commit also added a .gitignore entry for the untracked
            # file, the file may still exist in the cache but no longer be
            # git-ignored. So remove all files that are untracked and not
            # git-ignored (also removing git-ignored files would force
            # unnecessary redownloading of CIPD packages).
            #
            # Do the clean regardless of incremental cache to clean up untracked files
            # left by deleted submodules.
            #
            # It's important to do this *before* running hooks and fetching
            # packages so that the subsequent check-clean step catches files
            # added by git hooks or jiri packages that are not properly
            # git-ignored.
            self.m.jiri.clean()

        checkout = CheckoutResults(
            self.m,
            self._test_data.enabled,
            root_dir=path,
            project=project,
            remote=remote,
            project_base_revisions=project_base_revisions,
            base_manifest_revision=base_manifest_revision,
            cache_enabled=use_incremental_cache and not use_shared_cache,
            cache_type=cache_type,
            cache_commit_distance=cache_commit_distance,
            patched_changes=patched_changes,
            patched_changes_complete=patched_changes_complete,
        )
        checkout.sync_local_manifests(fetch_packages=fetch_packages)

        # Fetch custom toolchain if requested.
        if not self._clang_toolchain_dir:
            self._clang_toolchain_dir = self._fetch_toolchain_or_pgo_profile(
                path, "clang", self._clang_toolchain, "third_party/clang"
            )
        if not self._gcc_toolchain_dir:
            self._gcc_toolchain_dir = self._fetch_toolchain_or_pgo_profile(
                path, "gcc", self._gcc_toolchain, "third_party/gcc"
            )
        if not self._qemu_dir:
            self._qemu_dir = self._fetch_toolchain_or_pgo_profile(
                path, "qemu", self._qemu, "third_party/qemu"
            )
        if not self._rust_toolchain_dir:
            self._rust_toolchain_dir = self._fetch_toolchain_or_pgo_profile(
                path, "rust", self._rust_toolchain, "third_party/rust"
            )
        if not self._pgo_profile_path:
            self._pgo_profile_path = self._fetch_toolchain_or_pgo_profile(
                path, "pgo_profile", self._pgo_profile, "pgo"
            )

        # This information is consumed by `fx sync-to` to reproduce infra
        # checkouts locally.
        presentation.properties[self.CHECKOUT_INFO_PROPERTY] = {
            "manifest_project": project,
            "manifest_remote": remote,
            "manifest": manifest,
            "attributes": list(attributes),
            "base_manifest_revision": base_manifest_revision,
            "patches": patches,
        }

        return checkout

    def is_integration_project(self, project: str | None) -> bool:
        return project in ("integration", "smart-integration")

    def project(
        self,
        project_name: str,
        checkout_root: config_types.Path | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Returns metadata for a project in the checkout.

        Raises NoSuchProjectError if the project is not among the repos in
        the checkout.
        """
        if not checkout_root:
            checkout_root = self.m.context.cwd
        with self.m.context(cwd=checkout_root, infra_steps=True):
            output = self.m.jiri.project(projects=[project_name], **kwargs).json.output
            if not output:
                # The target_project may have been given based on the repo name
                # which may differ from the actual jiri project name. Search for any
                # projects where the remote matches the project_name and use if
                # there's only one.
                all_projects = self.m.jiri.project(list_remote=True).json.output
                matching_projects = []
                for info in all_projects:
                    if (
                        self.m.sso.sso_to_https(info["remote"]).split(".com/", 1)[1]
                        == project_name
                    ):
                        matching_projects.append(info)
                if len(matching_projects) == 1:
                    return matching_projects[0]
                raise self.m.jiri.NoSuchProjectError(
                    f"project {project_name!r} is not present in the checkout"
                )
        return output[0]

    def _resolve_cached_revision(self, project: str) -> str | None:
        """Return the revision of the project in the cache.

        Args:
            project (str): The name of the project to look in the cache for.

        Returns:
            A containing a git revision, or None if there is no cached checkout.
        """
        return self.m.jiri.get_import_revision(
            project,
            name="get cached revision",
            test_data="foobar",
            # The command will fail if a jiri root does not exist (i.e. if
            # we haven't started a checkout out), which is fine - we'll just
            # return None.
            ok_ret="any",
        )

    def _is_manifest_gitiles_commit(
        self, remote: str, commit: common_pb2.GitilesCommit
    ) -> bool:
        manifest_remote_url = urlparse(remote)
        host = commit.host
        # When using sso we only specify the lowest subdomain, by convention.
        if manifest_remote_url.scheme == "sso":
            host = host.split(".")[0]
        commit_remote = f"{manifest_remote_url.scheme}://{host}/{commit.project}"
        return commit_remote == remote

    def resolve_base_manifest_revision(
        self,
        remote: str,
        build_input: build_pb2.Build.Input | None = None,
        default_ref: str | None = None,
    ) -> str:
        """Resolves the base manifest revision for the current build input."""
        build_input = build_input or self.m.buildbucket.build.input
        if (
            "base_manifest_revision" in build_input.properties
            and build_input.properties["base_manifest_revision"]
        ):
            return str(build_input.properties["base_manifest_revision"])
        gitiles_commit = self._gitiles_commit or build_input.gitiles_commit
        if gitiles_commit.id and self._is_manifest_gitiles_commit(
            remote, gitiles_commit
        ):
            return gitiles_commit.id
        with self.m.context(infra_steps=True):
            branch = default_ref or "main"
            if build_input.gerrit_changes:
                change_details = self._get_change_details(build_input.gerrit_changes[0])
                branch = self._resolve_change_branch(build_input, change_details)
            return self._resolve_branch_head(remote, branch=branch)

    def _resolve_change_branch(
        self,
        build_input: build_pb2.Build.Input,
        change_details: dict[str, Any],
    ) -> str:
        change_branch = change_details["branch"]
        if "recipes_integration_ref_mapping" in build_input.properties:
            ref_mapping = build_input.properties["recipes_integration_ref_mapping"]
            assert isinstance(ref_mapping, struct_pb2.Struct)
            if f"refs/heads/{change_branch}" in ref_mapping:
                change_branch = str(ref_mapping[f"refs/heads/{change_branch}"]).replace(
                    "refs/heads/", ""
                )
        return change_branch

    def _resolve_branch_head(self, remote: str, branch: str) -> str:
        """Return the hash of the commit currently at the tip of a branch.

        Args:
            remote (str): The URL of the repository containing the branch.
            branch (str): Name of the branch to resolve (e.g. "main").
        """
        return self.m.git.get_remote_branch_head(
            url=self.m.sso.sso_to_https(remote),
            branch=branch,
            step_name=f"resolve head of {branch!r} branch",
        )

    def _apply_patch(
        self,
        patch_ref: str,
        patch_project: str,
        patch_host: str,
        rebase: bool,
        *,
        already_patched_projects: Container[str],
    ) -> tuple[str, str]:
        patch_project_info = self.project(patch_project)
        project_dir = self.m.path.cast_to_path(patch_project_info["path"])

        # "refs/changes/45/12345/1" -> "12345"
        change_num = patch_ref.split("/")[3]

        cl_link_name = f"{self.m.gerrit.host_basename(patch_host)}:{change_num}"
        cl_url = f"{patch_host}/{change_num}"

        with self.m.context(cwd=project_dir):
            # Resolve the revision that we patched on top of.
            patch_base_revision = self.m.git.rev_parse(
                "HEAD",
                step_test_data=lambda: cast(
                    recipe_test_api.RecipeTestApi, self.m.raw_io.test_api
                ).stream_output_text("abc123"),
            )

        if self._cherry_pick_patches:
            change_remote = f"{patch_host.replace('-review', '')}/{patch_project}"
            with self.m.context(cwd=project_dir):
                self.m.git.fetch(change_remote, patch_ref)
                self.m.git.cherry_pick("FETCH_HEAD").presentation.links[
                    cl_link_name
                ] = cl_url
                # After `jiri update` the checkout is in a detached HEAD state,
                # so the follow-up `jiri update` (which runs whenever any
                # project is patched) would discard the cherry-picks unless we
                # switch to a branch once per project.
                #
                # The actual branch name doesn't matter, but it must be unique
                # across builds (in case a cached checkout runs twice on the
                # same CL) and created only once per project (in case multiple
                # Depends-on patches target the same project in one build).
                if patch_project_info["name"] not in already_patched_projects:
                    self.m.git.raw_checkout(
                        branch=f"jiri_workaround_branch_{self.m.buildbucket.build.id}"
                    )
        else:
            self.m.jiri.patch(
                patch_ref,
                host=patch_host,
                project=patch_project_info["name"],
                rebase=rebase,
                rebase_revision=patch_base_revision if rebase else None,
            ).presentation.links[cl_link_name] = cl_url

        # It's difficult to figure out what commit the tryjob rebased a CL on
        # top of. So we simply log the last few commits here. (It's not
        # sufficient to log just the parent commit, because checking out a CL
        # at the top of a stack of open CLs will also check out and rebase all
        # the parent CLs on top of main).
        with self.m.context(cwd=project_dir):
            self.m.git.log(depth=10)
        return patch_project_info["name"], patch_base_revision

    def _read_package_overrides(self, path: config_types.Path) -> dict[str, Any]:
        """Reads package_overrides.json from the checkout root if present."""
        package_overrides_path = path / "package_overrides.json"
        self.m.path.mock_add_paths(package_overrides_path)
        if not self.m.path.exists(package_overrides_path):  # pragma: no cover
            return {}
        raw_overrides = self.m.file.read_json(
            "read package overrides",
            package_overrides_path,
        )
        # `file.read_json` defaults to `""` in recipe tests that do not mock
        # this step; treat only that test sentinel as absent overrides while
        # rejecting falsy non-objects (`[]`, `false`, `0`, `null`, `""`) in prod.
        if raw_overrides == "" and self._test_data.enabled:
            return {}
        if not isinstance(raw_overrides, dict):
            raise self.m.step.StepFailure(
                "package_overrides.json must contain a JSON object"
            )
        return raw_overrides

    def _resolve_override_dest_dir(
        self,
        checkout_root: config_types.Path,
        raw_dest: str,
    ) -> tuple[config_types.Path, str]:
        """Resolves and confines a Jiri destination path inside checkout_root."""
        sep = self.m.path.sep
        root_real = self.m.path.realpath(checkout_root)
        dest_real = self.m.path.realpath(raw_dest)
        rel = self.m.path.relpath(dest_real, root_real)
        if (
            not rel
            or rel in (".", "..")
            or rel.startswith(f"..{sep}")
            or rel.startswith(sep)
        ):
            raise self.m.step.StepFailure(
                f"package override destination {raw_dest!r} resolves outside "
                f"checkout root {root_real!r}"
            )
        return checkout_root.joinpath(*rel.split(sep)), rel

    def _resolve_package_overrides(
        self,
        checkout_root: config_types.Path,
        package_overrides: Mapping[str, Any],
    ) -> tuple[list[_PackageOverrideAction], list[str]]:
        """Resolves manifest destinations and skip sets before fetching."""
        default_test_data = [
            {
                "name": pkg,
                "path": str(checkout_root.joinpath("prebuilt", "third_party", pkg)),
                "version": "git_revision:0f3fc5584ab59ed7d53db93f5bd89d61f8fee337",
                "manifest": str(checkout_root.joinpath(pkg, "manifest")),
            }
            for pkg in package_overrides
        ]
        all_packages = self.m.jiri.package([], test_data=default_test_data)
        missing = sorted(
            set(package_overrides) - {entry["name"] for entry in all_packages}
        )
        if missing:
            raise self.m.step.StepFailure(
                f"packages in package_overrides.json not found in checkout: {missing}"
            )

        packages_by_dest: dict[str, set[str]] = {}
        for entry in all_packages:
            dest_real = self.m.path.realpath(entry["path"])
            packages_by_dest.setdefault(dest_real, set()).add(entry["name"])

        overridden_pkgs = set(package_overrides)
        actions: list[_PackageOverrideAction] = []
        for entry in all_packages:
            pkg_name = entry["name"]
            if pkg_name not in package_overrides:
                continue
            dest_dir, rel_path = self._resolve_override_dest_dir(
                checkout_root, entry["path"]
            )
            dest_real = self.m.path.realpath(dest_dir)
            unoverridden_siblings = (
                _packages_at_or_under_dest(dest_real, packages_by_dest, self.m.path.sep)
                - overridden_pkgs
            )
            actions.append(
                _PackageOverrideAction(
                    package=pkg_name,
                    dest_dir=dest_dir,
                    rel_path=rel_path,
                    cas_digest=package_overrides[pkg_name],
                    exclusive_dir=not unoverridden_siblings,
                )
            )
        actions.sort(key=lambda a: len(a.rel_path.split(self.m.path.sep)))
        return actions, sorted(overridden_pkgs)

    def _apply_package_overrides(
        self, actions: Sequence[_PackageOverrideAction]
    ) -> None:
        """Cleans target dirs safely and unpacks overrides before hooks."""
        dest_counts: dict[str, int] = {}
        for action in actions:
            dest_real = self.m.path.realpath(action.dest_dir)
            dest_counts[dest_real] = dest_counts.get(dest_real, 0) + 1
        sep = self.m.path.sep
        cleaned_dirs: set[str] = set()
        with (
            self.m.step.nest("apply package overrides"),
            self.m.context(infra_steps=True),
        ):
            for action in actions:
                dest_real = self.m.path.realpath(action.dest_dir)
                rel_label = action.rel_path.replace(".", "_")
                step_label = (
                    f"override {rel_label}"
                    if action.exclusive_dir and dest_counts[dest_real] == 1
                    else f"override {rel_label} {action.package.replace('.', '_')}"
                )
                with self.m.step.nest(step_label):
                    if action.exclusive_dir:
                        if not any(
                            dest_real == cleaned
                            or dest_real.startswith(f"{cleaned}{sep}")
                            for cleaned in cleaned_dirs
                        ):
                            # Remove any existing exclusive directory once so
                            # cached checkouts do not retain stale files or
                            # Jiri's `.jiri_cache_hash` stamp without wiping
                            # earlier overrides sharing or nested under the
                            # same directory.
                            cleaned_dirs.add(dest_real)
                            self.m.file.rmtree(
                                "remove existing directory", action.dest_dir
                            )
                    else:
                        # Best-effort cleanup: `rmtree` cannot be used on a
                        # shared directory without deleting un-overridden
                        # sibling or nested packages, so remove only
                        # `.jiri_cache_hash`. This ensures the next normal
                        # build restores pinned CIPD contents, whereas
                        # consecutive override builds on the same shared
                        # directory can retain unoverwritten files from an
                        # earlier override.
                        self.m.file.remove(
                            "remove jiri cache hash",
                            action.dest_dir / ".jiri_cache_hash",
                        )
                    self.m.cas_util.download(action.cas_digest, action.dest_dir)

    def _recursively_collect_dependencies(
        self,
        change_details: dict[str, Any],
        gerrit_host: str,
        patchset: int | None = None,
        visited: set[tuple[str, str, str, str]] | None = None,
        fetch_unsubmitted_changes: bool = True,
        include_self: bool = True,
    ) -> list[dict[str, Any]]:
        """Walk a CL's dependency graph to collect patches in application order.

        There are two kinds of dependencies walked here:
        1. Unsubmitted Git parent CLs in the same Gerrit stack (always walked
           for their own `Depends-on` footers; included only when
           `self._cherry_pick_patches` is true).
        2. Explicit `Depends-on` footer CLs (possibly in other repos/hosts),
           which are always included.

        Args:
            change_details (Dict): A change detail dictionary returned from
                change detail gerrit request
            gerrit_host (str): The gerrit host this change belongs to. This is
                needed because this is not included in the change_detail.
            patchset (int): The patchset number of the change whose commit
                message should be parsed for Depends-on footers. Defaults to the
                latest patchset if unset, so the latest patchset is used for all
                dependencies but the triggering patchset is used for the CL that
                triggered the build.
            visited (Set): A set of (gerrit_host, project, branch, change_id)
                keys already visited during DFS traversal, used to avoid
                duplicate patches and infinite loops on circular dependencies.
            fetch_unsubmitted_changes (bool): Whether to fetch and walk
                unsubmitted parent CLs in this change's Gerrit stack.
            include_self (bool): Whether to append this change after its
                dependencies.

        Returns:
            A deduplicated list of patches in application order (dependencies
            first, then the change itself if `include_self` is True).

        Raises:
            StepFailure: A dependency is missing, ambiguous, or not trusted.
        """

        if visited is None:
            visited = set()

        key = (
            self.m.gerrit.normalize_host(gerrit_host.lower()),
            change_details["project"],
            change_details["branch"],
            change_details["change_id"],
        )

        # We have already visited this change, return early.
        if key in visited:
            return []

        # Mark this CL as visited before recursing to avoid infinite loops on
        # circular dependencies and duplicate entries on diamonds.
        visited.add(key)

        # Use the current patchset if unspecified.
        if patchset is None:
            current_rev = change_details["revisions"][
                # Use `current_revision` instead of `current_revision_number`
                # because `current_revision_number` is sometimes out of date
                # relative to the contents of `revisions`, i.e. it points to a
                # revision that's not actually the latest one.
                change_details["current_revision"]
            ]
        else:
            current_rev = None
            for rev_info in change_details["revisions"].values():
                if rev_info["_number"] == patchset:
                    current_rev = rev_info
                    break
            assert current_rev, f"patchset {patchset} missing from revisions"

        commit_message = current_rev["commit"]["message"]
        ref = current_rev["ref"]

        patches = []
        ancestors = []
        parents_complete = True

        # 1. Walk unsubmitted Git parent CLs in the same stack before
        # `Depends-on` footers so a parent also listed in `Depends-on` uses the
        # exact patchset the child is based on (and skips an extra stack RPC).
        if fetch_unsubmitted_changes:
            unsubmitted_changes_info = self.m.gerrit.unsubmitted_changes_in_stack(
                "fetch unsubmitted parent changes",
                f"{change_details['project']}~{change_details['branch']}~{change_details['change_id']}",
                query_params=[
                    "LABELS",
                    "ALL_REVISIONS",
                    "ALL_COMMITS",
                    "MESSAGES",
                    "SUBMIT_REQUIREMENTS",
                    "NON_VISIBLE_CHANGES",
                ],
                host=gerrit_host,
                max_attempts=3,
                test_data=cast(
                    recipe_test_api.RecipeTestApi, self.m.json.test_api
                ).output({"changes": []}),
            ).json.output
            # Unsubmitted parent changes that the build can't see can't be
            # identified.
            if unsubmitted_changes_info.get("non_visible_changes"):
                parents_complete = False
            rev_to_change_details = {}
            for details in unsubmitted_changes_info["changes"]:
                for revision in details["revisions"].keys():
                    rev_to_change_details[revision] = details
            # Walk Git ancestry directly (decoupled from `visited`) to collect
            # all transitive unsubmitted parents in closest-first order for
            # ResultDB metadata, then recurse in reverse (bottom-up) order so a
            # `visited` hit on an intermediate parent at another patchset cannot
            # skip deeper ancestors or their `Depends-on` footers.
            ancestor_revs = []
            revs_to_process = [current_rev]
            while revs_to_process:
                rev_details = revs_to_process.pop()
                for parent in rev_details["commit"].get("parents", []):
                    parent_change_details = rev_to_change_details.get(parent["commit"])
                    if parent_change_details:
                        parent_rev_details = parent_change_details["revisions"][
                            parent["commit"]
                        ]
                        revs_to_process.append(parent_rev_details)
                        ancestor_revs.append(
                            (parent_change_details, parent_rev_details)
                        )
                        parent_change = self._gerrit_change_record(
                            gerrit_host, parent_change_details, parent_rev_details
                        )
                        if parent_change:
                            ancestors.append(parent_change)
                        else:
                            parents_complete = False

            for parent_change_details, parent_rev_details in reversed(ancestor_revs):
                patches.extend(
                    self._recursively_collect_dependencies(
                        parent_change_details,
                        gerrit_host,
                        patchset=parent_rev_details["_number"],
                        visited=visited,
                        # No need to fetch unsubmitted changes since they are
                        # already collected in `ancestor_revs`.
                        fetch_unsubmitted_changes=False,
                        # When cherry-picking, each commit is applied
                        # individually, so include unsubmitted parent changes
                        # explicitly. Otherwise, `jiri patch` pulls stacked
                        # parent changes automatically when patching the
                        # top-level change, so only include the parent's own
                        # dependencies.
                        include_self=self._cherry_pick_patches,
                    )
                )

        # 2. Walk explicit `Depends-on` footer dependencies.
        dependencies = self.m.gerrit_dependency_satisfy.read_depends_on_footers(
            commit_message, gerrit_host
        )
        for host, change_id in dependencies:
            host_id = self.m.gerrit.host_basename(host)
            try:
                changes = self.m.gerrit.change_query(
                    f"get dependency status for {host_id}:{change_id}",
                    f"change:{change_id}",
                    host=host,
                    query_params=[
                        "ALL_REVISIONS",
                        "CURRENT_COMMIT",
                        "DETAILED_ACCOUNTS",
                        "DETAILED_LABELS",
                    ],
                    test_data=cast(
                        recipe_test_api.RecipeTestApi, self.m.json.test_api
                    ).output(
                        [
                            {
                                "_number": 100,
                                "branch": "main",
                                "change_id": change_id,
                                "project": "fuchsia",
                                "current_revision": "g7h8i9",
                                "revisions": {
                                    "g7h8i9": {
                                        "_number": 9,
                                        "ref": "refs/changes/00/100/9",
                                        "commit": {
                                            "message": f"Test message\n\nChange-Id: {change_id}"
                                        },
                                        "uploader": {"email": "nobody@google.com"},
                                    },
                                },
                            }
                        ]
                    ),
                ).json.output
            except self.m.step.StepFailure:  # pragma: no cover
                # For public builders running on public CLs that have internal
                # dependencies, this will fail. It's fine to ignore any such
                # dependencies since the internal dependencies won't be
                # included in the public builders' checkouts anyway, only for
                # the internal builders that run on the public CL.
                self.m.step.active_result.presentation.status = "SUCCESS"
                self.m.step.active_result.presentation.step_text = "no access"
                continue

            if len(changes) > 1:
                # If the CL got cherry-picked onto multiple branches, assume the
                # footer is referring to the one on the same branch as the parent
                # CL.
                changes = [
                    c for c in changes if c["branch"] == change_details["branch"]
                ]

            if not changes:  # pragma: no cover
                raise self.m.step.StepFailure(
                    "Depends-on footer's referenced CL does not exist"
                )
            if len(changes) != 1:  # pragma: no cover
                raise self.m.step.StepFailure(
                    "Depends-on footer does not resolve to a unique CL"
                )

            self._ensure_trusted(changes[0], host)
            patches.extend(
                self._recursively_collect_dependencies(
                    changes[0],
                    host,
                    # `patchset` is intentionally left unset because there's no
                    # mechanism to specify a particular patchset in `Depends-on`
                    # footers, so we always use the latest patchset of any
                    # dependencies.
                    patchset=None,
                    visited=visited,
                )
            )

        if include_self:
            self._patch_gerrit_changes[self._patch_key(host=gerrit_host, ref=ref)] = (
                _PatchGerritChanges(
                    change=self._gerrit_change_record(
                        gerrit_host, change_details, current_rev
                    ),
                    unsubmitted_parents=tuple(ancestors),
                    parents_complete=parents_complete,
                )
            )
            patches.append(
                {
                    "host": f"https://{gerrit_host}",
                    "project": change_details["project"],
                    "ref": ref,
                }
            )

        return patches

    def _patch_key(self, host: str, ref: str) -> _PatchKey:
        """Returns a key that uniquely identifies a patch across Gerrit hosts."""
        return _PatchKey(host=self.m.gerrit.normalize_host(host.lower()), ref=ref)

    def _gerrit_change_record(
        self,
        gerrit_host: str,
        change_details: dict[str, Any],
        rev_details: dict[str, Any],
    ) -> _GerritChange | None:
        """Returns the ResultDB changelist fields for a change revision.

        Returns None if Gerrit didn't return the change or patchset number.
        """
        change = change_details.get("_number")
        patchset = rev_details.get("_number")
        if not change or not patchset:
            return None
        return _GerritChange(
            # Gerrit hosts are case-insensitive, but ResultDB only accepts
            # lower-case hosts.
            host=self.m.gerrit.normalize_host(gerrit_host.lower()),
            project=change_details["project"],
            change=change,
            patchset=patchset,
        )

    def _is_trusted(self, change_details: dict[str, Any]) -> bool:
        """Return whether a dependency change can be trusted.

        A change is trusted if the uploader of its current patchset is from a
        trusted domain, or if somebody from a trusted domain gave it the
        maximum Code-Review vote.
        """
        current_revision = change_details["revisions"][
            change_details["current_revision"]
        ]
        uploader: dict[str, Any] = current_revision.get("uploader", {})
        if _is_trusted_email(uploader.get("email")):
            return True

        label: dict[str, Any] = change_details.get("labels", {}).get("Code-Review", {})
        max_value = max((int(x) for x in label.get("values", ())), default=0)
        for vote in label.get("all", ()):
            approved = vote.get("value", 0) == max_value > 0
            if approved and _is_trusted_email(vote.get("email")):
                return True

        return False

    def _ensure_trusted(self, change_details: dict[str, Any], gerrit_host: str) -> None:
        """Fail the build if a dependency change can't be trusted."""
        if self._is_trusted(change_details):
            return

        host_id = self.m.gerrit.host_basename(gerrit_host)
        change_name = f"{host_id}:{change_details['_number']}"
        failure = (
            f"Dependency {change_name} was neither uploaded by nor approved "
            "by a Googler, so it cannot be included in this build."
        )
        pres = self.m.step.empty(f"untrusted {change_name}").presentation
        pres.status = self.m.step.FAILURE
        pres.step_summary_text = failure
        pres.links[change_name] = self.m.gerrit.change_link(
            change_details["_number"], host=gerrit_host
        )
        raise self.m.step.StepFailure(failure)

    def _get_change_details(self, gerrit_change: common_pb2.GerritChange) -> dict:
        """Fetches the details of a Gerrit change.

        Successful fetch results are cached.

        Retries if the response does not include details for the desired
        patchset, as replication lag may cause recently created patchsets to not
        immediately appear in responses from all Gerrit backends.

        Returns:
            A dict representing the change details.
        """

        def impl() -> dict[str, Any]:
            step = self.m.gerrit.change_details(
                name="get change details",
                change_id=f"{gerrit_change.project}~{gerrit_change.change}",
                host=gerrit_change.host,
                query_params=[
                    "ALL_REVISIONS",
                    "ALL_COMMITS",
                ],
                test_data=cast(
                    recipe_test_api.RecipeTestApi, self.m.json.test_api
                ).output(
                    {
                        "_number": 100,
                        "branch": "main",
                        "change_id": "Idc82d1483b4be8480aaa87bb48af8d03cfa45858",
                        "project": "fuchsia",
                        # Fake the existence of one patchset newer than the
                        # triggering patchset to make sure we still use the
                        # triggering patchset.
                        "current_revision": "def456",
                        "revisions": {
                            "abc123": {
                                "_number": gerrit_change.patchset,
                                "ref": f"refs/changes/00/100/{gerrit_change.patchset}",
                                "commit": {
                                    "message": "Test message\n\nChange-Id: Idc82d1483b4be8480aaa87bb48af8d03cfa45858\n"
                                },
                            },
                            "def456": {
                                "_number": gerrit_change.patchset + 1,
                                "ref": f"refs/changes/00/100/{gerrit_change.patchset + 1}",
                                "commit": {
                                    "message": "Test message\n\nChange-Id: Idc82d1483b4be8480aaa87bb48af8d03cfa45858\n"
                                },
                            },
                        },
                    }
                ),
            )
            current_patchsets = [
                rev
                for rev in step.json.output["revisions"].values()
                if rev["_number"] == gerrit_change.patchset
            ]
            if not current_patchsets:
                step.presentation.status = self.m.step.INFRA_FAILURE
                step.presentation.step_text = (
                    f"missing details for patchset {gerrit_change.patchset}"
                )
                # Cause `impl()` to fail so we retry until Gerrit returns the
                # desired patchset.
                raise self.m.step.InfraFailure(
                    f"Failed to fetch details for patchset {gerrit_change.patchset}. "
                    f"This may be due to Gerrit replication lag."
                )
            return step.json.output

        cache_key = (gerrit_change.host, gerrit_change.project, gerrit_change.change)
        if cache_key not in self._change_details_cache:
            self._change_details_cache[cache_key] = self.m.utils.retry(
                impl, max_attempts=7, sleep=15, backoff_factor=2
            )
        return self._change_details_cache[cache_key]

    def _get_release_version(self, path: config_types.Path) -> ReleaseVersion | None:
        """Get release version corresponding to HEAD."""
        with self.m.step.nest("resolve release version") as presentation:
            release_version = self.m.release.ref_to_release_version(
                ref="HEAD",
                repo_path=path / "integration",
            )
            # Fuchsia's buildmon service depends on this property being set.
            presentation.properties[self.RELEASE_VERSION_PROPERTY] = str(
                release_version
            )
        return release_version

    def _get_release_branch(self, path: config_types.Path) -> str | None:
        with self.m.step.nest("resolve release branch") as presentation:
            ref = self.m.buildbucket.build.input.gitiles_commit.ref
            ref = ref.removeprefix("refs/heads/")
            if self.m.release.validate_branch(ref):
                # If the builder's triggering ref was the branch itself, we're
                # done.
                branch = ref
            else:
                # Some builders trigger on tags rather than on branch refs. In
                # that case, we need to check which branch the commit is on.
                with self.m.context(cwd=path / "integration"):
                    branches = [
                        branch
                        for branch in self.m.git.branch(
                            contains=ref.removeprefix("refs/tags/"),
                            remotes=True,
                            step_name="list branches containing commit",
                        )
                        if self.m.release.validate_branch(branch)
                    ]
                if not branches:
                    presentation.step_text = "(not on a release branch)"
                    return None
                if len(branches) > 1:
                    # Some commits show up on multiple release branches, but
                    # it's unusual for builds to be triggered on those commits
                    # because a new branch will generally be initialized with a
                    # new commit that's only on that branch. So it's probably ok
                    # to just give up in this case.
                    presentation.step_text = "(on multiple release branches)"
                    return None
                branch = branches[0]
            presentation.step_text = branch
            # NOTE: Downstream product testing depends on this output property.
            presentation.properties[self.RELEASE_BRANCH_PROPERTY] = branch
            return branch

    def _fetch_toolchain_or_pgo_profile(
        self,
        path: config_types.Path,
        name: str,
        toolchain: InputProperties.CustomCheckout,
        cipd_package: str,
    ) -> config_types.Path | str:
        """Fetch prebuilt toolchain or PGO profile from CAS or CIPD.

        Args:
            path (Path): The Fuchsia checkout root.
            name (str): Name of the toolchain (e.g. "clang").
            toolchain (CustomCheckout): Information about where to
                download the toolchain or PGO profile from for the custom checkout.
            cipd_package (str): The name of the CIPD package to download if
                toolchain_info["type"] is "cipd".

        Returns: A Path to the root of a directory where the toolchain or PGO profile was downloaded.
        """
        if not (toolchain.cas_digest or toolchain.cipd_version):
            return ""
        with self.m.step.nest(f"{name}_toolchain"), self.m.context(infra_steps=True):
            toolchain_dir = path / "prebuilt" / "third_party" / name / "custom"
            if toolchain.cas_digest:
                self.m.cas_util.download(
                    step_name="download",
                    digest=toolchain.cas_digest,
                    output_dir=toolchain_dir,
                    cas_instance=toolchain.cas_instance,
                )
            elif toolchain.cipd_version:
                pkgs = self.m.cipd.EnsureFile()
                # NOTE: This isn't correct for Rust, which uses separate
                # host/target CIPD packages, but the Rust package owners don't
                # care about testing custom CIPD packages.
                pkgs.add_package(
                    "fuchsia/%s/${platform}" % cipd_package, toolchain.cipd_version
                )
                self.m.cipd.ensure(toolchain_dir, pkgs)
            return toolchain_dir

    def _incremental_cache_ctx(
        self, use_incremental_cache: bool
    ) -> contextlib.AbstractContextManager[Any]:
        """Returns a context manager for guarding the incremental checkout dir.

        ... or else a no-op context manager if incremental caches are disabled.

        Checkout caches are necessary for supporting incremental builds because
        doing a fresh checkout would reset all files' mtimes, which would result
        in a full build because it would appear to the build system that all
        files had been modified since the last build.

        Note that incremental builds are specific to the Fuchsia project and are
        not relevant in the general case of checking out a Jiri project.
        """
        if use_incremental_cache:
            return self.m.cache.guard("incremental")
        return contextlib.nullcontext()
