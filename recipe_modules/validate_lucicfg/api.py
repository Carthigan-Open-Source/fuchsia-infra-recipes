# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import re
from collections.abc import Container, Iterator
from typing import TYPE_CHECKING

from recipe_engine import config_types, recipe_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    builder_common as builder_common_pb2,
    project_config as project_config_pb2,
)
from PB.go.chromium.org.luci.cv.api.config.v2 import config as cv_config_pb2
from PB.recipe_modules.fuchsia.validate_lucicfg.options import Options

from RECIPE_MODULES.fuchsia.validate_lucicfg.test_api import (
    CQ_BUILDERS_DELETED_MSG,
    NEW_BUILDERS_IN_CQ_MSG,
)

if TYPE_CHECKING:
    from . import DEPS, TEST_API

# lucicfg version used when the `lucicfg_ensure_file` option is not set.
# TODO(olivernewman): Convert each repository that uses this recipe to declare a
# compatible lucicfg version in a cipd.ensure checked into the repo that this
# recipe can use. Then remove support for installing a default version.
DEFAULT_LUCICFG_VERSION = "git_revision:23d142175f4dc17791ff85df9b8af144377d73a1"
LUCICFG_CIPD_PACKAGE = "infra/tools/luci/lucicfg/${platform}"


class ValidateLucicfgApi(recipe_api.RecipeApi):
    """Module for polling, parsing, and validating luci config files."""

    m: DEPS
    test_api: TEST_API

    NEW_BUILDERS_IN_CQ_MSG = NEW_BUILDERS_IN_CQ_MSG
    CQ_BUILDERS_DELETED_MSG = CQ_BUILDERS_DELETED_MSG

    def __call__(
        self,
        checkout_root: config_types.Path,
        opts: Options,
        check_race_conditions: bool = True,
    ) -> None:
        """Test a LUCI config.

        Args:
            checkout_root: Path to checkout of config repo, with any triggering CLs
                applied
            opts: validate_lucicfg module options (see options.proto)
            check_race_conditions: Whether to also check for config deployment
                race conditions. Set to False if the caller intends to call
                check_race_conditions() itself at a later point.
        """
        assert opts.starlark_paths, "starlark_paths must not be empty"

        if opts.lucicfg_ensure_file:
            # TODO(olivernewman): The cleanup directory is supposed to already
            # exist, so we shouldn't need to re-ensure it in order to call
            # `mkdtemp()`. Figure out why the cleanup directory doesn't already
            # exist, and remove this step if possible.
            self.m.file.ensure_directory("ensure cleanup dir", self.m.path.cleanup_dir)
            lucicfg_dir = self.m.path.mkdtemp("lucicfg")
            self.m.cipd.ensure(
                lucicfg_dir,
                checkout_root / opts.lucicfg_ensure_file,
                "install lucicfg",
            )
            # Assumes that the ensure file installs lucicfg in the root of the CIPD
            # directory.
            lucicfg_path = lucicfg_dir / "lucicfg"
        else:
            lucicfg_path = self.m.cipd.ensure_tool(
                LUCICFG_CIPD_PACKAGE, DEFAULT_LUCICFG_VERSION
            )

        with self.m.step.nest("validate"), self.m.defer.context() as defer:
            for relative_path in opts.starlark_paths:
                defer(
                    self._validate,
                    checkout_root,
                    lucicfg_path,
                    relative_path,
                    opts.generate_script,
                )

        if check_race_conditions:
            self.check_race_conditions(checkout_root, opts)

    def check_race_conditions(
        self, checkout_root: config_types.Path, opts: Options
    ) -> None:
        """Check for LUCI config deployment race conditions.

        Args:
            checkout_root: Path to checkout of config repo, with any triggering CLs
                applied
            opts: validate_lucicfg module options (see options.proto)
        """
        # The LUCI Config service tracks the "main" branch of all config repos, so
        # we should skip the race condition check if we're running on a branch other
        # than "main" because:
        #   1. Comparing the local (non-main) configs to the deployed (main) configs
        #      will likely return spurious failures, e.g. if the local
        #      commit-queue.cfg file references builders that have been deleted at
        #      HEAD.
        #   2. It doesn't matter if there are any race conditions in config changes
        #      on non-main branches, because the changes won't be deployed to LUCI
        #      Config anyway; config changes on non-main branches are only necessary
        #      to modify generated files that are consumed by other parts of the
        #      infrastructure.
        if opts.generated_dir and self.m.buildbucket_util.triggering_branch == "main":
            with self.m.step.nest("check for config deployment race conditions"):
                self.m.utils.retry(
                    lambda: self._check_for_deployment_race_conditions(
                        checkout_root / opts.generated_dir,
                    ),
                    max_attempts=opts.max_attempts or 20,
                    sleep=opts.retry_sleep_secs or 60,
                    backoff_factor=1,
                )

    def _validate(
        self,
        checkout_root: config_types.Path,
        lucicfg_path: config_types.Path,
        rel_starlark_path: str,
        generate_script: str,
    ) -> None:
        # Run within the checkout root so we can pass a relative path to
        # lucicfg, so any error messages will include relative paths rather than
        # system-specific absolute paths.
        with self.m.context(cwd=checkout_root):
            ret = self.m.step(
                str(rel_starlark_path),
                [
                    lucicfg_path,
                    "validate",
                    "-log-level",
                    "error",
                    "-strict",
                    "-fail-on-warnings",
                    rel_starlark_path,
                ],
                ok_ret=(0, 1),
                stderr=self.m.raw_io.output_text(add_output_log=True),
            )
        if ret.retcode:
            ret.presentation.status = self.m.step.FAILURE
            stderr = ret.stderr.strip()
            if generate_script:
                # Replace instructions to run `lucicfg generate "file"` with an
                # instruction to run a wrapper script instead, if one is
                # configured. This is a bit fragile since it assumes the lucicfg
                # output contains a certain string if the files need to be
                # regenerated, but it's fine since it's not the end of the world
                # if this breaks, it's just a UX enhancement.
                stderr = re.sub(
                    r"`lucicfg generate .*`", f"`{generate_script}`", stderr
                )
            raise self.m.step.StepFailure(
                "`lucicfg validate` failed:\n\n"
                + self.m.buildbucket_util.summary_message(
                    stderr,
                    truncation_message="(truncated, see stderr for full output)",
                )
            )

    def _check_for_deployment_race_conditions(
        self, generated_dir: config_types.Path
    ) -> None:
        """
        There are some types of LUCI config changes that introduce race
        conditions in the process of deploying the updated config files to their
        corresponding services.

        For example, it's not safe to simultaneously create a new builder and add
        it to CQ, because CQ might ingest the updated configs before Buildbucket
        and try to trigger the builder before Buildbucket even knows it exists.
        This causes CQ to error out and add confusing comments to CLs.

        To avoid this specific race condition, we compare the modified version of
        commit-queue.cfg with the live version of cr-buildbucket.cfg to make sure
        that even if CQ ingests the updated configs before Buildbucket does, CQ
        won't try to trigger any builders that don't yet exist.

        We also check that the live version of commit-queue.cfg doesn't reference
        any builders that will soon be deleted, which would cause the same issue
        if Buildbucket ingests the config changes before CQ does.

        There are other race conditions that we don't bother checking here; for
        example, it's technically not safe to immediately start running a new
        builder in CI by adding it to luci-scheduler.cfg. However, LUCI scheduler
        trigger failures don't produce user-visible error messages like CQ
        trigger failures, so it's not as big a deal. Also, adding new builders to
        CI is a very common workflow (adding builders to CQ is somewhat more
        rare) and it would be annoying if that always required two separate
        changes.
        """
        self.m.path.mock_add_directory(generated_dir / "fuchsia")
        self.m.path.mock_add_directory(generated_dir / "fuchsia_internal")
        self.m.luci_config.clear_cache()

        # Our luci configs are set up such that each LUCI project's config files
        # are in a subdirectory of the "generated" directory whose name is the same
        # as the project name.
        project_dirs = [
            path
            for path in self.m.file.listdir(
                "find projects",
                generated_dir,
                test_data=["fuchsia", "fuchsia_internal", "foo.txt"],
            )
            if self.m.path.isdir(path)
        ]

        all_live_builders = set()
        all_local_builders = set()
        all_known_projects = set()

        for project_dir in project_dirs:
            project = self.m.path.basename(project_dir)

            live_bb_config = self.m.luci_config.buildbucket(
                project=project,
                # lucicfg may use newer versions of the config proto files than
                # recipes and may emit fields that recipes don't know about,
                # which should be ignored here.
                allow_unknown_fields=True,
            )
            all_live_builders.update(self._all_builder_names(project, live_bb_config))

            local_bb_config = self.m.luci_config.buildbucket(
                project=project,
                local_dir=project_dir / "luci",
                allow_unknown_fields=True,
            )
            all_local_builders.update(self._all_builder_names(project, local_bb_config))
            all_known_projects.add(project)

        for project_dir in project_dirs:
            project = self.m.path.basename(project_dir)

            cq_config_path = project_dir.joinpath("luci", "commit-queue.cfg")
            self.m.path.mock_add_paths(cq_config_path)
            if not self.m.path.exists(cq_config_path):  # pragma: no cover
                # Skip projects that don't have CQ set up.
                continue

            local_cq_config = self.m.luci_config.commit_queue(
                project=project,
                local_dir=project_dir / "luci",
                allow_unknown_fields=True,
            )

            # Make sure that the new CQ config won't try to trigger non-existent builders.
            nonexistent_builders = self._nonexistent_cq_builders(
                local_cq_config, all_live_builders, all_known_projects
            )
            if nonexistent_builders:
                msg = NEW_BUILDERS_IN_CQ_MSG + "".join(
                    [f"\n- {b}" for b in nonexistent_builders]
                )
                raise self.m.step.StepFailure(
                    self.m.buildbucket_util.summary_message(msg, escape_markdown=False)
                )

            live_cq_config = self.m.luci_config.commit_queue(
                project=project,
                allow_unknown_fields=True,
            )
            # Make sure that the existing CQ config won't try to trigger builders
            # that we're deleting.
            nonexistent_builders = self._nonexistent_cq_builders(
                live_cq_config, all_local_builders, all_known_projects
            )
            if nonexistent_builders:
                msg = CQ_BUILDERS_DELETED_MSG + "".join(
                    [f"\n- {b}" for b in nonexistent_builders]
                )
                raise self.m.step.StepFailure(
                    self.m.buildbucket_util.summary_message(msg, escape_markdown=False)
                )

    def _all_builder_names(
        self, project_name: str, bb_config: project_config_pb2.BuildbucketCfg
    ) -> Iterator[str]:
        for bucket in bb_config.buckets:
            for builder in bucket.swarming.builders:
                yield self.m.buildbucket_util.full_builder_name(
                    builder_common_pb2.BuilderID(
                        project=project_name,
                        bucket=bucket.name,
                        builder=builder.name,
                    )
                )

    def _nonexistent_cq_builders(
        self,
        cq_config: cv_config_pb2.Config,
        all_known_builders: Container[str],
        all_known_projects: Container[str],
    ) -> list[str]:
        """Checks that all builders in cq_config are known to Buildbucket.

        Returns the names of any CQ builders that aren't in the list of builders
        known to Buildbucket.
        """
        nonexistent_builders = set()
        for group in cq_config.config_groups:
            for builder in group.verifiers.tryjob.builders:
                # Includable-only builders are only run if a special footer is in a
                # change's commit message. Usage of the footer is rare enough that
                # we're willing to allow errors in that case, in exchange for making
                # it easier to add and remove builders from CQ.
                if builder.includable_only:
                    continue
                # Some cq groups may reference builders from other projects, so
                # they cannot be validated here.
                project = builder.name.split("/")[0]
                if project not in all_known_projects:
                    continue
                if builder.name not in all_known_builders:
                    nonexistent_builders.add(builder.name)
        return sorted(nonexistent_builders)
