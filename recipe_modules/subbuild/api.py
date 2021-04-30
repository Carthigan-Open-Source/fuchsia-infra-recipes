# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import attr
from google.protobuf import json_format

from recipe_engine import recipe_api
from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2


@attr.s
class SubbuildResult(object):
    """Subbuild result metadata."""

    builder = attr.ib(type=str)
    build_id = attr.ib(type=str)
    url = attr.ib(type=str, default=None)
    build_proto = attr.ib(type=build_pb2.Build, default=None)


class SubbuildApi(recipe_api.RecipeApi):
    """API for launching subbuilds and collecting the results."""

    def __init__(self, *args, **kwargs):
        super(SubbuildApi, self).__init__(*args, **kwargs)

    def launch(
        self,
        builder_names,
        presentation,
        pass_parent_properties=True,
        extra_properties=None,
        set_swarming_parent_run_id=True,
        hide_in_gerrit=True,
    ):
        """Launches builds with buildbucket or led.

        If the current task was launched with led, then subbuilds will also be
        launched with led.

        Args:
          builder_names (list(str)): The names of the builders to launch.
          presentation (StepPresentation): The presentation to add logs to.
          pass_parent_properties (bool): Whether to pass parent properties to
            subbuilds.
          extra_properties (dict): The extra set of properties to launch the
            builders with. These will override the parent properties that will be
            passed to the children by default.
          set_swarming_parent_run_id (bool): Whether to set swarming parent run
            ID on buildbucket builds.
          hide_in_gerrit (bool): Hide buildbucket subbuilds in the Gerrit UI.

        Returns:
          launched_builds (dict): The launched_builds is a map from builder name
          to the corresponding SubbuildResult.
        """
        parent_properties = self.m.properties.thaw() if pass_parent_properties else {}
        # These are reserved by kitchen and swarming. See
        # https://chromium.googlesource.com/infra/infra/+/2c2389a00fcdb93d90a628f941814f2abd34428e/go/src/infra/tools/kitchen/cook.go#266
        # and https://chromium.googlesource.com/infra/infra/+/7fcd559afa7a866a5ad039019e6ef6a91922e09c/appengine/cr-buildbucket/validation.py#36.
        # We also should not override the 'recipe' of the child builder.
        # TODO(fxb/49577): Move to properties recipe_module.
        reject_keys = {
            "$recipe_engine/path",
            "$recipe_engine/step",
            "bot_id",
            "path_config",
            "buildbucket",
            "$recipe_engine/buildbucket",
            "buildername",
            "branch",
            "repository",
            "$recipe_engine/runtime",
            "recipe",
            # Subbuilds should use their server-defined autocorrelator settings
            # rather than inheriting the parent, since the autocorrelator tool
            # is sensitive to exact builder names.
            "$fuchsia/autocorrelator",
        }
        properties = {
            key: val
            for key, val in parent_properties.items()
            if key and key not in reject_keys
        }
        if extra_properties:
            properties.update(extra_properties)

        # If this task was launched by led, we launch the child with led as well.
        # This lets us ensure that the parent and child use the same version of
        # the recipes code. That is a requirement for testing, as well as for
        # avoiding the need to do soft transitions when updating the interface
        # between the parent and child recipes.
        if self.m.led.launched_by_led:
            builds = self._launch_with_led(builder_names, properties)
        else:
            builds = self._launch_with_buildbucket(
                builder_names,
                properties,
                set_swarming_parent_run_id=set_swarming_parent_run_id,
                hide_in_gerrit=hide_in_gerrit,
            )
        for builder, build in builds.iteritems():
            presentation.links[builder] = build.url
        return builds

    def _launch_with_led(self, builder_names, properties):
        parent = self.m.buildbucket.build.builder
        edit_args = []
        for k, v in properties.items():
            edit_args.extend(["-p", "%s=%s" % (k, self.m.json.dumps(v))])
        edit_cr_cl_arg = None
        bb_input = self.m.buildbucket.build_input
        if bb_input.gerrit_changes:
            gerrit_change = bb_input.gerrit_changes[0]
            edit_cr_cl_arg = "https://%s/c/%s/+/%d" % (
                gerrit_change.host,
                gerrit_change.project,
                gerrit_change.change,
            )

        builds = {}
        for builder_name in builder_names:
            led_data = self.m.led(
                "get-builder",
                "luci.%s.%s:%s" % (parent.project, parent.bucket, builder_name),
            )
            # led reduces the priority of tasks by 10 from their values in
            # buildbucket which we do not want.
            # TODO(crbug.com/1138533) Add an option to led to handle this.
            led_data.result.buildbucket.bbagent_args.build.infra.swarming.priority -= 10
            led_data = led_data.then("edit", *edit_args)
            if edit_cr_cl_arg:
                led_data = led_data.then("edit-cr-cl", edit_cr_cl_arg)
            led_data = self.m.led.inject_input_recipes(led_data)
            launch_res = led_data.then("launch", "-modernize")
            task_id = launch_res.launch_result.task_id
            build_url = "https://ci.chromium.org/swarming/task/%s?server=%s" % (
                task_id,
                launch_res.launch_result.swarming_hostname,
            )
            builds[builder_name] = SubbuildResult(
                builder=builder_name, build_id=task_id, url=build_url
            )
        return builds

    def _launch_with_buildbucket(
        self,
        builder_names,
        properties,
        set_swarming_parent_run_id=True,
        hide_in_gerrit=True,
    ):
        reqs = []
        swarming_parent_run_id = (
            self.m.swarming.task_id if set_swarming_parent_run_id else None
        )
        bb_tags = {"skip-retry-in-gerrit": "subbuild"}
        if hide_in_gerrit:
            bb_tags["hide-in-gerrit"] = "subbuild"
        # If the parent build is under the list of "experimental" tryjobs in
        # Gerrit, then we want subbuilds to show up there as well.
        # TODO(crbug.com/1204512): The buildbucket recipe module should handle
        # this itself. Delete this logic once the upstream bug is fixed.
        if self.m.cq.active and self.m.cq.experimental:
            bb_tags["cq_experimental"] = "true"
        for builder_name in builder_names:
            reqs.append(
                self.m.buildbucket.schedule_request(
                    builder=builder_name,
                    properties=properties,
                    swarming_parent_run_id=swarming_parent_run_id,
                    priority=None,  # Leave unset to avoid overriding priority from configs.
                    tags=self.m.buildbucket.tags(**bb_tags),
                )
            )
        scheduled_builds = self.m.buildbucket.schedule(reqs, step_name="schedule")
        builds = {}
        for build in scheduled_builds:
            build_url = "https://ci.chromium.org/b/%s" % build.id
            builds[build.builder.builder] = SubbuildResult(
                builder=build.builder.builder, build_id=build.id, url=build_url
            )
        return builds

    def collect(self, build_ids, presentation):
        """Collects builds with the provided build_ids.

        Args:
          build_ids (list(str)): The list of build ids to collect results for.
          presentation (StepPresentation): The presentation to add logs to.

        Returns:
          A map from build IDs to the corresponding SubbuildResult.
        """
        if self.m.led.launched_by_led:
            builds = self._collect_from_led(build_ids, presentation)
        else:
            builds = self._collect_from_buildbucket(build_ids)
        return builds

    def get_property(self, build_proto, property_name):
        """Retrieve an output property from a subbuild's Build proto.

        Ensures a clear and unified missing property error message across all
        builders that use this recipe module.
        """
        try:
            return build_proto.output.properties[property_name]
        except ValueError:
            raise self.m.step.InfraFailure(
                "Subbuild did not set the %r output property" % property_name
            )

    def _collect_from_led(self, task_ids, presentation):
        swarming_results = self.m.swarming.collect(
            "collect", task_ids, output_dir=self.m.path["cleanup"]
        )
        builds = {}
        for result in swarming_results:
            task_id = result.id
            # Led launch ensures this file is present in the task root dir.
            build_proto_path = result.output_dir.join("build.proto.json")
            build_proto_json = self.m.file.read_text(
                "read build.proto.json", build_proto_path
            )
            build_proto = build_pb2.Build()
            presentation.logs[
                "%s-build.proto.json" % result.id
            ] = build_proto_json.splitlines()
            json_format.Parse(build_proto_json, build_proto)
            builds[task_id] = SubbuildResult(
                builder=build_proto.builder.builder,
                build_id=task_id,
                build_proto=build_proto,
            )
        return builds

    def _collect_from_buildbucket(self, build_ids):
        bb_fields = self.m.buildbucket.DEFAULT_FIELDS.union({"summary_markdown"})
        # As of 2019-11-18, timeout defaults to something too short.
        # We never want this step to time out. We'd rather the whole build time out.
        builds = self.m.buildbucket.collect_builds(
            [int(build_id) for build_id in build_ids],
            interval=20,  # Lower from default of 60 b/c we're impatient.
            timeout=24 * 60 * 60,
            step_name="collect",
            fields=bb_fields,
        )
        for build_id, build in builds.iteritems():
            builds[build_id] = SubbuildResult(
                builder=build.builder.builder, build_id=build_id, build_proto=build
            )
        return builds
