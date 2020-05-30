# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
from google.protobuf import json_format
from google.protobuf import text_format

from recipe_engine import recipe_test_api
from PB.go.chromium.org.luci.buildbucket.proto import rpc as rpc_pb2


class SubbuildTestApi(recipe_test_api.RecipeTestApi):
    def ci_build_message(self, builder, output_props=None, **kwargs):
        """Generates a CI Buildbucket Build message.

        Args:
          builder (str): The builder name.
          output_props (Dict): Output properties to set on the build.
          kwargs: Forwarded to BuildbucketApi.ci_build_message.

        See BuildBucketTestApi.ci_build_message for full parameter documentation.
        """
        msg = self.m.buildbucket.ci_build_message(builder=builder, **kwargs)
        msg.output.properties.update(output_props if output_props else {})
        return msg

    def try_build_message(self, builder, output_props=None, **kwargs):
        """Generates a try Buildbucket Build message.

        Args:
          builder (str): The builder name.
          output_props (Dict): Output properties to set on the build.
          kwargs: Forwarded to BuildbucketApi.try_build_message.

        See BuildBucketTestApi.try_build_message for full parameter documentation.
        """
        msg = self.m.buildbucket.try_build_message(builder=builder, **kwargs)
        msg.output.properties.update(output_props if output_props else {})
        return msg

    def child_build_steps(self, builds, launch_step="build", collect_step="build"):
        """Generates step data to schedule and collect from child builds.

        Args:
          builds (list(build_pb2.Build)): The builds to schedule and collect from.
        """
        responses = []
        for build in builds:
            responses.append(
                dict(schedule_build=dict(id=build.id, builder=build.builder))
            )
        mock_schedule_data = self.m.buildbucket.simulated_schedule_output(
            step_name="%s.schedule" % launch_step,
            batch_response=rpc_pb2.BatchResponse(responses=responses,),
        )

        mock_collect_data = self.m.buildbucket.simulated_collect_output(
            step_name="%s.collect" % collect_step, builds=builds,
        )
        return mock_schedule_data + mock_collect_data

    def child_led_steps(
        self,
        api,
        builds,
        launch_step="build",
        collect_step="build",
        props={},
        tryjob=False,
    ):
        """Generates step data to schedule and collect from child builds.

        Args:
          builds (list(build_pb2.Build)): The builds to schedule and collect from.
        """
        change_prop = {
            "$recipe_engine/buildbucket": {
                "build": {
                    "input": {
                        "gerritChanges": {
                            "change": "12345",
                            "host": "fuchsia-review.googlesource.com",
                            "project": "fuchsia",
                        }
                    }
                }
            }
        }
        steps = []
        task_results = []
        i = 0
        for build in builds:
            i += 1
            suffix = ""
            led_edit_suffix = ""
            if i > 1:
                suffix = " (%d)" % i
                # For each builder that's launched, `led edit` will be called twice.
                # This suffix is for the first `led edit` step. Its suffix should be
                # every odd number starting from 3 (for the first step, the suffix is
                # empty).
                #
                # Ex.
                # builder1 steps: `led edit`, `led edit (2)`
                # builder2 steps: `led edit (3)`, `led edit (4)`
                led_edit_suffix = " (%d)" % (i * 2 - 1)
            task_results.append(
                self.m.swarming.task_result(id=build.id, name=build.builder.builder)
            )
            led_data = self.m.led.get_builder(
                api, "%s.led get-builder%s" % (launch_step, suffix)
            ).edit_properties("%s.led edit%s" % (launch_step, led_edit_suffix), **props)
            if tryjob:
                led_data.edit_properties(
                    "%s.led edit-cr-cl%s" % (launch_step, suffix), **change_prop
                )
            # This covers the second `led edit` step. Its suffix should be multiples
            # of 2.
            led_data.edit_input_recipes(
                "%s.led edit (%d)" % (launch_step, (i * 2)), isolated_hash="new hash"
            )
            steps.append(led_data.step_data)
            launch_data = {
                "swarming": {
                    "host_name": "chromium-swarm.appspot.com",
                    "task_id": str(build.id),
                }
            }
            steps.append(
                self.step_data(
                    "%s.led launch%s" % (launch_step, suffix),
                    stdout=self.m.json.output(launch_data),
                )
            )
            steps.append(
                self.step_data(
                    "%s.read build.proto.json%s" % (collect_step, suffix),
                    self.m.file.read_text(json_format.MessageToJson(build)),
                )
            )
        ret = self.step_data(
            "%s.collect" % collect_step, self.m.swarming.collect(task_results)
        )
        for s in steps:
            ret += s
        return ret
