# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import json

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia.utils import cached_property, pluralize

from PB.go.chromium.org.luci.buildbucket.proto import builder as builder_pb2
from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.go.chromium.org.luci.buildbucket.proto import (
    builds_service as builds_service_pb2,
)


class PresubmitUtilApi(recipe_api.RecipeApi):
    """APIs for running presubmit tests in external projects."""

    def __init__(self, *args, **kwargs):
        super(PresubmitUtilApi, self).__init__(*args, **kwargs)
        self.gerrit_host = None
        self.gerrit_project = None

    def orchestrate(
        self,
        cl_subject=None,
        file_edits=None,
        gclient_variables=None,
        ref=None,
        timeout_secs=None,
        tryjobs=None,
        tryjobs_gerrit_host=None,
        trigger_tryjobs=False,
        tryjobs_wait_secs=None,
    ):
        """Orchestrate a presubmit run in an external project.

        The external project support one of:
          1. File-edit-based overrides.
          2. Overrides via gclient properties.

        TODO(fxbug.dev/91556): Add support for package_overrides.json.

        Args:
          cl_subject (str): Subject of the CL for informational purposes.
          gclient_variables (dict): Variables to pass to gclient.
          ref (str): Test against this ref.
          timeout_secs (int): Timeout for external tests completion.
          tryjobs (list(str)): Builder names of tryjobs to orchestrate.
          tryjobs_gerrit_host (str): Alternate Gerrit hostname for searching
            tryjobs, as they may be registered under a different host than
            self.gerrit_host.
          trigger_tryjobs (bool): Whether to explicitly trigger tryjobs instead
            of applying CQ label.
          tryjobs_wait_secs (int): Time to wait for tryjobs to initialize after
            applying CQ label.
        """
        change_num = None
        patchset_num = None

        if not gclient_variables:
            change_info = self._create_cl(
                "create CL",
                subject=cl_subject,
                file_edits=file_edits,
                ref=ref,
            )
            change_num = change_info["number"]
            patchset_num = change_info["revisions"][change_info["current_revision"]][
                "number"
            ]
        try:
            # If we aren't explicitly triggering tryjobs, build IDs are resolved
            # during collection.
            build_ids = None
            # If we are, build IDs are provided by the trigger output.
            if trigger_tryjobs:
                properties = None
                if gclient_variables:
                    properties = {
                        "gclient_variables": gclient_variables,
                    }
                build_ids = [
                    b.id
                    for b in self._trigger_tryjobs(
                        "trigger tryjobs",
                        change_num=change_num,
                        patchset_num=patchset_num,
                        builders=tryjobs,
                        gerrit_host=tryjobs_gerrit_host,
                        properties=properties,
                    )
                ]
            else:
                self._trigger_cq(
                    "trigger CQ+1",
                    change_num=change_num,
                    # If we're collecting tryjobs, don't wait on CQ to complete.
                    wait=not bool(tryjobs),
                    timeout_secs=timeout_secs,
                )
            if tryjobs:
                # Give tryjobs time to start after applying CQ label.
                # This is only required in the case that we used CQ to trigger
                # tryjobs, not when we have triggered the tryjobs explicitly.
                if not trigger_tryjobs:
                    self.m.time.sleep(tryjobs_wait_secs)
                self._collect_tryjobs(
                    "collect tryjobs",
                    change_num=change_num,
                    patchset_num=patchset_num,
                    # If build ids are not known, then we implicitly created
                    # tryjobs by applying the CQ label, and must specify the
                    # builders to search for.
                    builders=tryjobs if not build_ids else None,
                    build_ids=build_ids,
                    gerrit_host=tryjobs_gerrit_host,
                    timeout_secs=timeout_secs,
                )
        finally:
            if change_num:
                self._abandon_cl("abandon CL", change_num=change_num)

    def package_overrides(self, step_name, packages_by_manifest, cas_digest_by_package):
        """Return JSON which conforms to the package_overrides.json schema.

        Args:
          step_name (str): Name of the step.
          packages_by_manifest (dict(str,list)): Mapping from manifest path
            to list of packages that are pinned in that manifest and should be
            overridden.
          cas_digest_by_package (dict(str,str)): Mapping from package to CAS
            digest.
        """
        package_overrides = {}
        for manifest, packages in packages_by_manifest.items():
            package_overrides[manifest] = [
                [package, cas_digest_by_package[package]] for package in packages
            ]
        package_overrides_json = json.dumps(package_overrides, indent=2, sort_keys=True)
        self.m.step.empty(step_name).presentation.logs[
            "package_overrides_json"
        ] = package_overrides_json
        return package_overrides_json

    def _create_cl(self, step_name, subject, file_edits, ref=None, presentation=None):
        """Create a CL.

        Args:
          step_name (str): Name of the step.
          subject (str): Commit message subject of CL.
          file_edits (seq((str, str))): A sequence of file edits, where each
            file edit is a pair of strings: (filepath, contents).
          ref (str): Author CL against this ref.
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
            args += ["-file-edit", "%s:%s" % (filepath, contents)]
        if ref:
            args += ["-ref", ref]
        step = self._run(step_name, "create-cl", args, infra_step=True)
        change_info = step.json.output
        presentation = presentation or step.presentation
        presentation.links["gerrit_link"] = "https://%s/c/%s/+/%d" % (
            self.gerrit_host,
            self.gerrit_project,
            change_info["number"],
        )
        return change_info

    def _trigger_cq(
        self,
        step_name,
        change_num,
        wait=False,
        timeout_secs=3600,
    ):
        """Trigger dryrun on a CL and optionally wait for completion.

        Args:
          step_name (str): Name of the step.
          change_num (int): Gerrit change number.
          wait (bool): If set, wait for completion.
          timeout (str): How long to wait for completion in seconds.
        """
        args = [
            "-change-num",
            change_num,
        ]
        if wait:
            args += [
                "-wait",
                "-timeout",
                "%ds" % timeout_secs,
            ]
        args.append("-dryrun")
        self._run(step_name, "trigger-cq", args)

    def _abandon_cl(self, step_name, change_num):
        """Abandon a CL.

        Args:
          step_name (str): Name of the step.
          change_num (int): Gerrit change number.
        """
        args = [
            "-change-num",
            change_num,
        ]
        self._run(step_name, "abandon-cl", args, infra_step=True)

    def _trigger_tryjobs(
        self,
        step_name,
        builders,
        change_num=None,
        patchset_num=None,
        gerrit_host=None,
        properties=None,
    ):
        """Trigger tryjobs on a Buildbucket-based presubmit.

        Args:
            step_name (str): Name of the step.
            builders (seq(str)): A sequence of builder names to trigger.
            change_num (int or None): Gerrit change number.
            patchset_num (int or None): Gerrit change's patchset number.
            gerrit_host (str): If specified, trigger tryjobs under this Gerrit
              host. Otherwise, use module's Gerrit host.
            properties (dict or None): Input properties for the tryjobs.
        """
        reqs = []
        for builder in builders:
            project, bucket, builder_name = builder.split("/")
            req = self.m.buildbucket.schedule_request(
                builder=builder_name,
                project=project,
                bucket=bucket,
                # Emulate "Choose Tryjobs" plugin.
                gerrit_changes=[
                    common_pb2.GerritChange(
                        host=gerrit_host or self.gerrit_host,
                        project=self.gerrit_project,
                        change=change_num,
                        patchset=patchset_num,
                    ),
                ]
                if change_num
                else [],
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
        with self.m.step.nest(step_name):
            return self.m.buildbucket.schedule(reqs, step_name="schedule")

    def _collect_tryjobs(
        self,
        step_name,
        builders=None,
        change_num=None,
        patchset_num=None,
        build_ids=None,
        gerrit_host=None,
        timeout_secs=3600,
        raise_on_failure=True,
    ):
        """Collect tryjobs on a Buildbucket-based presubmit.

        Args:
          step_name (str): Name of the step.
          builders (seq(str)): A sequence of builder names to collect. Cannot
            be combined with `build_ids`.
          change_num (int or None): Gerrit change number.
          patchset_num (int or None): Gerrit change's patchset number.
          build_ids (seq(str)): A sequence of build ids to collect. Cannot be
            be combined with `builders`.
          gerrit_host (str): If specified, search tryjobs registered under this
            Gerrit host. Otherwise, use module's Gerrit host.
          timeout_secs (int): How long to attempt collection in seconds.
          raise_on_failure (bool): Whether to raise on tryjob failure(s).

        Raises:
          InfraFailure: One or more tryjobs completed with INFRA_FAILURE status.
          StepFailure: One or more tryjobs completed with FAILURE status.
        """
        with self.m.step.nest(step_name) as presentation:
            assert (
                builders or build_ids
            ), "only one of builders or build_ids may be specified"
            if builders:
                assert (
                    change_num and patchset_num
                ), "cannot search builders without a patchset"
                predicates = []
                for builder in builders:
                    project, bucket, builder_name = builder.split("/")
                    predicate = builds_service_pb2.BuildPredicate(
                        builder=builder_pb2.BuilderID(
                            project=project,
                            bucket=bucket,
                            builder=builder_name,
                        ),
                        gerrit_changes=[
                            common_pb2.GerritChange(
                                host=gerrit_host or self.gerrit_host,
                                project=self.gerrit_project,
                                change=change_num,
                                patchset=patchset_num,
                            ),
                        ],
                    )
                    predicates.append(predicate)
                build_ids = [
                    b.id
                    for b in self.m.buildbucket.search(
                        step_name="search",
                        predicate=predicates,
                    )
                ]
                if len(build_ids) < len(builders):
                    presentation.status = self.m.step.EXCEPTION
                    raise self.m.step.InfraFailure(
                        "expected search results to contain %d builds, got %d; "
                        "builds may have failed to have been scheduled, or the "
                        "queried builders may not exist"
                        % (len(builders), len(build_ids)),
                    )
            builds = self.m.buildbucket.collect_builds(
                step_name="collect",
                build_ids=build_ids,
                timeout=timeout_secs,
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
                    gerrit_link = "https://%s/c/%s/+/%d" % (
                        self.gerrit_host,
                        self.gerrit_project,
                        change_num,
                    )
                raise self.m.step.StepFailure(
                    "%s failed:%s\n\n%s"
                    % (
                        pluralize("external tryjob", len(failed_tryjobs)),
                        " see [gerrit UI](%s):" % gerrit_link if gerrit_link else "",
                        "\n".join(["- %s" % t for t in failed_tryjobs]),
                    )
                )
            return builds

    def _run(self, step_name, subcmd_name, args, infra_step=False):
        assert self.gerrit_host
        assert self.gerrit_project
        cmd = [
            self._presubmit_util_tool,
            subcmd_name,
            "-gerrit-host",
            self.gerrit_host,
            "-gerrit-project",
            self.gerrit_project,
        ] + args
        return self.m.step(step_name, cmd, infra_step=infra_step)

    @cached_property
    def _presubmit_util_tool(self):
        return self.m.ensure_tool("cl-util", self.resource("tool_manifest.json"))
