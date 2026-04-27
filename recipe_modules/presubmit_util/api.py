# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import json

from recipe_engine import recipe_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipe_modules.fuchsia.presubmit_util.options import Options

from RECIPE_MODULES.fuchsia.utils import nice_duration, pluralize


class PresubmitUtilApi(recipe_api.RecipeApi):
    """APIs for running presubmit tests in external projects."""

    Options = Options

    def orchestrate(
        self,
        options,
        cl_subject=None,
        file_edits=None,
        package_overrides=None,
        gclient_variables=None,
        extra_downstream_tests: list[str] | None = None,
    ):
        """Orchestrate a presubmit run in an external project.

        The external project must support at least one of:
          1. File-edit-based overrides.
          2. Overrides via gclient properties.

        Args:
          options (presubmit_util.Options): The Options containing a list of
            downstream projects to test against.
          cl_subject (str): Subject of the CL for informational purposes.
          file_edits (list): List of (file, file_contents) pairs to edit.
          package_overrides (dict(str,str)): Mapping from package to CAS
            digest to populate package_overrides.json.
          gclient_variables (dict): Variables to pass to gclient.
            Unused for gerrit-CQ based (non-tryjob-explicit) presubmit targets.
          extra_downstream_tests (list[str] | None): Extra arguments to pass to tests.
        """
        file_edits = file_edits or []

        if package_overrides:
            file_edits += [
                (
                    "package_overrides.json",
                    json.dumps(package_overrides, indent=2, sort_keys=True),
                ),
            ]

        triggered_presubmits = []
        with self.m.step.nest("trigger presubmits"):
            for downstream_project in options.downstream_projects:
                change_num, buildbucket_ids = self._start_downstream_presubmit(
                    downstream_project=downstream_project,
                    gclient_variables=gclient_variables,
                    file_edits=file_edits,
                    cl_subject=cl_subject,
                    extra_downstream_tests=extra_downstream_tests,
                    include_sub_invs=downstream_project.include_sub_invs,
                )
                triggered_presubmits.append(
                    (downstream_project, change_num, buildbucket_ids)
                )

        failing_presubmits = []
        with (
            self.m.step.nest("collect presubmits"),
            self.m.time.timeout(options.timeout_secs),
        ):
            for downstream_project, change_num, buildbucket_ids in triggered_presubmits:
                try:
                    self._collect_downstream_presubmit(
                        downstream_project,
                        change_num,
                        buildbucket_ids,
                        timeout=options.timeout_secs,
                    )
                except self.m.step.StepFailure as e:
                    timeout_exc = self.m.step.StepFailure(
                        f"presubmit timed out after {nice_duration(options.timeout_secs)}"
                    )
                    if e.had_timeout:
                        e = timeout_exc
                    failing_presubmits.append((downstream_project, e))

        with self.m.step.nest("cleanup presubmits"):
            for downstream_project, change_num, _ in triggered_presubmits:
                has_hardcoded_cl = (
                    downstream_project.change_number
                    and downstream_project.patchset_number
                )
                if change_num and not has_hardcoded_cl:
                    self._abandon_cl(downstream_project, change_num)

        if failing_presubmits:
            raise self.m.step.StepFailure(
                "%s failed: %s\n\n\n%s"
                % (
                    pluralize("downstream presubmit", len(failing_presubmits)),
                    ", ".join(
                        [
                            self._get_name(downstream_project)
                            for downstream_project, _ in failing_presubmits
                        ]
                    ),
                    "\n\n\n".join(
                        [str(exception) for _, exception in failing_presubmits]
                    ),
                )
            )

    def _start_downstream_presubmit(
        self,
        downstream_project,
        gclient_variables,
        file_edits,
        cl_subject,
        extra_downstream_tests,
        include_sub_invs=False,
    ):
        """Start a presubmit against a downstream project.

        A gerrit change will be created if necessary. See below for explanation.

        The builders run either against the specified Gerrit change, or with the
        specific gclient variables set via properties in order to modify the
        checkout contents.
        """
        # Input validation.
        assert bool(downstream_project.gerrit_host) == bool(
            downstream_project.gerrit_project
        ), "Either both gerrit_host and gerrit_projects must be supplied, or neither."
        assert file_edits or gclient_variables or downstream_project.update_script, (
            "Either file_edits, package_overrides, gclient_variables, or update_script must be specified to meaningfully run a presubmit."
        )
        assert not extra_downstream_tests or downstream_project.tryjobs, (
            "extra_downstream_tests is only supported if downstream_project.tryjobs is set."
        )
        assert not downstream_project.change_number or not (
            file_edits or downstream_project.update_script
        ), "If change_number is set, file_edits and update_script should be unset."
        assert bool(downstream_project.change_number) == bool(
            downstream_project.patchset_number
        ), "Either both change_number and patchset_number must be supplied, or neither."

        change_num = None
        patchset_num = None
        buildbucket_ids = None

        if downstream_project.update_script:
            assert (
                downstream_project.gerrit_host and downstream_project.gerrit_project
            ), (
                "If update_script is set for the downstream project, gerrit_host and gerrit_project must be set."
            )
            assert not file_edits, (
                "If update_script is set for the downstream project, file_edits should be None."
            )
            with self.m.step.nest(
                f"{self._get_name(downstream_project)}: run update_script"
            ) as presentation:
                root_checkout_dir, _ = self.m.git_checkout(
                    "https://"
                    + downstream_project.gerrit_host.replace("-review", "")
                    + "/"
                    + downstream_project.gerrit_project,
                    # Limit the depth to 1 since we only need the most recent version.
                    depth=1,
                )
                with self.m.context(cwd=root_checkout_dir):
                    self.m.step(
                        f"run {downstream_project.update_script}",
                        [
                            root_checkout_dir / downstream_project.update_script,
                            "--no-commit",
                            "--build-id",
                            str(self.m.buildbucket.build.id),
                        ],
                    )

                    change = self.m.auto_roller.attempt_roll(
                        self.m.auto_roller.Options(
                            remote="https://"
                            + downstream_project.gerrit_host.replace("-review", "")
                            + "/"
                            + downstream_project.gerrit_project,
                            # Never submit the change, it is only used to run presubmit
                            dry_run=True,
                            push_options=["banned-words~skip"],
                            push_timeout_secs=60 * 60,
                            labels_to_set={
                                downstream_project.presubmit_trigger_label: 1,
                                "Commit-Queue": 0,
                            }
                            if downstream_project.presubmit_trigger_label
                            else {},
                            commit_untracked=True,
                        ),
                        repo_dir=root_checkout_dir,
                        commit_message=cl_subject,
                        wait_for_presubmit=False,
                    )

                    details = change.get_details("get change details")
                    change_num = details["_number"]
                    patchset_num = details["current_revision_number"]
                    presentation.links["gerrit_link"] = self._change_url(
                        downstream_project, change_num
                    )
        else:
            # Optionally create a CL.
            # In certain cases need not edit any files to meaningfully
            # presubmit, such as when only setting gclient_variables
            # alongside presubmit selecting specific tryjobs is sufficient.
            # For these cases we need not create a CL.
            if file_edits and downstream_project.gerrit_host:
                change_info = self._create_cl(
                    downstream_project,
                    subject=cl_subject,
                    file_edits=file_edits,
                )
                change_num = change_info["number"]
                patchset_num = change_info["revisions"][
                    change_info["current_revision"]
                ]["number"]
            if downstream_project.change_number:
                change_num = downstream_project.change_number
                patchset_num = downstream_project.patchset_number

        # Trigger downstream builders.
        if downstream_project.tryjobs:
            # Trigger tryjobs directly, skipping presubmit.
            properties = {}
            if gclient_variables:
                properties["gclient_variables"] = gclient_variables
            if extra_downstream_tests:
                # Some fuchsia-owned recipes allow this property, and it only works
                # for builders that use those recipes.
                properties["extra_downstream_tests"] = list(extra_downstream_tests)
            buildbucket_ids = self._trigger_tryjobs(
                downstream_project,
                change_num=change_num,
                patchset_num=patchset_num,
                properties=properties,
                include_sub_invs=include_sub_invs,
            )

        # If specific tryjobs are not listed, it's sufficient to trigger presubmit
        # and wait for presubmit to finish rather than waiting on the individual
        # builders.
        #
        # If an update_script was supplied, we set a label above and do not need
        # to do that here.
        elif not downstream_project.update_script:
            self._trigger_presubmit(
                downstream_project,
                change_num=change_num,
                labels={
                    downstream_project.presubmit_trigger_label or "Commit-Queue": 1
                },
            )

        return change_num, buildbucket_ids

    def _collect_downstream_presubmit(
        self,
        downstream_project,
        change_num,
        buildbucket_ids,
        timeout,
    ):
        """Waits for presubmit or some tryjobs to complete on a downstream project."""
        if buildbucket_ids:
            self._collect_tryjobs(
                downstream_project,
                timeout=timeout,
                change_num=change_num,
                build_ids=buildbucket_ids,
            )
        else:
            self._wait_for_presubmit(
                downstream_project, change_num=change_num, timeout=timeout
            )

    def _create_cl(self, downstream_project, subject, file_edits, presentation=None):
        """Create a CL.

        Args:
          downstream_project (presubmit_util.DownstreamProject): The downstream
            project's presubmit specification.
          subject (str): Commit message subject of CL.
          file_edits (seq((str, str))): A sequence of file edits, where each
            file edit is a pair of strings: (filepath, contents).
          presentation (Step): Add links to this step, if specified. Otherwise,
            add links to the step generated by this call.

        Returns:
          gerritpb.ChangeInfo: The CL's change info.
        """
        args = [
            "-subject",
            subject,
            "-json-output",
            self.m.json.output(),
        ]
        for filepath, contents in file_edits:
            args += ["-file-edit", f"{filepath}:{contents}"]
        if downstream_project.ref:
            args += ["-ref", downstream_project.ref]
        step = self._run(
            f"{self._get_name(downstream_project)}: create CL",
            downstream_project,
            "create-cl",
            args,
            infra_step=True,
        )
        change_info = step.json.output
        presentation = presentation or step.presentation
        presentation.links["gerrit_link"] = self._change_url(
            downstream_project, int(change_info["number"])
        )
        return change_info

    def _trigger_presubmit(self, downstream_project, change_num, labels):
        """Trigger dryrun on a CL.

        Args:
          downstream_project (presubmit_util.DownstreamProject): The downstream
            project's presubmit specification.
          change_num (int): Gerrit change number.
          labels (dict): Gerrit labels to apply to the change.
        """
        args = [
            "-change-num",
            change_num,
        ]
        for key, value in labels.items():
            args.extend(["-labels", f"{key}={value}"])
        self._run(
            f"{self._get_name(downstream_project)}: trigger presubmit",
            downstream_project,
            "trigger-presubmit",
            args,
        )

    def _wait_for_presubmit(self, downstream_project, change_num, timeout):
        """Wait on a presubmit attempt for completion and get its status.

        Args:
          downstream_project (presubmit_util.DownstreamProject): The downstream
            project's presubmit specification.
          change_num (int): Gerrit change number.
          timeout (int): Timeout in seconds.
        """
        args = [
            "-change-num",
            change_num,
            "-json-output",
            self.m.json.output(),
        ]
        if downstream_project.presubmit_status_gerrit_label:
            args.extend(
                ["-gerrit-label", downstream_project.presubmit_status_gerrit_label]
            )

        # It's not possible to add links to the "wait for presubmit" step until
        # it completes, so instead attach a Gerrit link to a separate preceding
        # step so it's easy to navigate to the CL while presubmits are running.
        gerrit_link = self._change_url(downstream_project, change_num)
        self.m.step.empty(
            f"{self._get_name(downstream_project)}: change URL"
        ).presentation.links["gerrit link"] = gerrit_link

        step = self._run(
            f"{self._get_name(downstream_project)}: wait for presubmit",
            downstream_project,
            "wait-for-presubmit",
            args,
            # Doesn't actually have any effect since the timeout is also set at
            # a higher level, but setting a timeout is necessary in order for
            # this step to be mocked as having timed out in tests.
            timeout=timeout,
        )
        passed = step.json.output
        if not passed:
            step.presentation.status = self.m.step.FAILURE
            raise self.m.step.StepFailure(
                f"Presubmit attempt failed. See [gerrit UI]({gerrit_link})"
            )

    def _abandon_cl(self, downstream_project, change_num):
        """Abandon a CL.

        Args:
          downstream_project (presubmit_util.DownstreamProject): The downstream
            project's presubmit specification.
          change_num (int): Gerrit change number.
        """
        args = [
            "-change-num",
            change_num,
        ]
        self._run(
            f"{self._get_name(downstream_project)}: abandon CL",
            downstream_project,
            "abandon-cl",
            args,
            infra_step=True,
        )

    def _trigger_tryjobs(
        self,
        downstream_project,
        change_num=None,
        patchset_num=None,
        properties=None,
        include_sub_invs=False,
    ):
        """Trigger tryjobs on a Buildbucket-based presubmit.

        Args:
            downstream_project (presubmit_util.DownstreamProject): The
              downstream project's presubmit specification.
            change_num (int or None): Gerrit change number.
            patchset_num (int or None): Gerrit change's patchset number.
            properties (dict or None): Input properties for the tryjobs.
        """
        reqs = []
        for builder in downstream_project.tryjobs:
            project, bucket, builder_name = builder.split("/")
            req = self.m.buildbucket.schedule_request(
                builder=builder_name,
                project=project,
                bucket=bucket,
                # Emulate "Choose Tryjobs" plugin.
                gerrit_changes=(
                    [
                        common_pb2.GerritChange(
                            host=downstream_project.tryjobs_gerrit_host
                            or downstream_project.gerrit_host,
                            project=downstream_project.gerrit_project,
                            change=change_num,
                            patchset=patchset_num,
                        ),
                    ]
                    if change_num
                    else []
                ),
                properties=properties,
                # Use the server-defined settings rather than inheriting the
                # parent build's settings. The parent build's settings should
                # not necessarily match the tryjobs' settings, e.g. when
                # crossing infrastructures.
                exe_cipd_version=None,
                experimental=None,
                inherit_buildsets=False,
                gitiles_commit=None,
                priority=None,
            )
            reqs.append(req)
        with self.m.step.nest(f"{self._get_name(downstream_project)}: trigger tryjobs"):
            builds = self.m.buildbucket.schedule(
                reqs,
                step_name="schedule",
                # Don't propagate ResultDB data from the tryjobs by default.
                # It may be useful, but it can result in a huge amount of
                # ResultDB data if we're running many tryjobs. We also don't
                # want to pollute our ResultDB data with data from other
                # projects.
                include_sub_invs=include_sub_invs,
            )
        return [b.id for b in builds]

    def _collect_tryjobs(
        self,
        downstream_project,
        change_num=None,
        build_ids=None,
        timeout=None,
        raise_on_failure=True,
    ):
        """Collect tryjobs on a Buildbucket-based presubmit.

        Args:
          downstream_project (presubmit_util.DownstreamProject): The downstream
            project's presubmit specification.
          change_num (int or None): Gerrit change number.
          build_ids (seq(str)): A sequence of build ids to collect. Cannot be
            be combined with downstream_project.tryjobs.
          raise_on_failure (bool): Whether to raise on tryjob failure(s).

        Raises:
          InfraFailure: One or more tryjobs completed with INFRA_FAILURE status.
          StepFailure: One or more tryjobs completed with FAILURE status.
        """
        with self.m.step.nest(f"{self._get_name(downstream_project)}: collect tryjobs"):
            builds = self.m.buildbucket.collect_builds(
                step_name="collect",
                build_ids=build_ids,
                # The timeout is never actually enforced here since we actually
                # want `api.time.timeout()` to enforce timeouts on an
                # aggregate-level when collecting all external project
                # presubmits.
                # It's only specified here to override the default timeout of
                # 1 hour since it's not possible to specify an indefinite
                # timeout.
                timeout=timeout,
            )
            try:
                self.m.buildbucket_util.display_builds(
                    step_name="display",
                    builds=builds.values(),
                    raise_on_failure=raise_on_failure,
                )
            except self.m.step.StepFailure:
                failed_tryjobs = [
                    b.builder.builder
                    for b in builds.values()
                    if b.status != common_pb2.SUCCESS
                ]
                gerrit_link = None
                if change_num:
                    gerrit_link = self._change_url(downstream_project, change_num)
                raise self.m.step.StepFailure(
                    "%s failed:%s\n\n%s"
                    % (
                        pluralize("external tryjob", len(failed_tryjobs)),
                        f" see [gerrit UI]({gerrit_link}):" if gerrit_link else "",
                        "\n".join([f"- {t}" for t in failed_tryjobs]),
                    )
                )
            return builds

    def _get_name(self, downstream_project):
        """Gets a best-effort name identifier for the given presubmit option."""
        return (
            downstream_project.name
            or downstream_project.gerrit_project
            or pluralize("tryjob", len(downstream_project.tryjobs))
        )

    def _change_url(self, downstream_project, change_num):
        return f"https://{downstream_project.gerrit_host}/c/{downstream_project.gerrit_project}/+/{change_num}"

    def _run(self, step_name, downstream_project, subcmd_name, args, **kwargs):
        assert downstream_project.gerrit_host
        assert downstream_project.gerrit_project
        cmd = [
            self._presubmit_util_tool,
            subcmd_name,
            "-gerrit-host",
            downstream_project.gerrit_host,
            "-gerrit-project",
            downstream_project.gerrit_project,
        ] + args
        return self.m.step(step_name, cmd, **kwargs)

    @property
    def _presubmit_util_tool(self):
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/infra/cl-util/${platform}",
        )
