# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import datetime

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from google.protobuf import json_format
from recipe_engine import recipe_test_api

from RECIPE_MODULES.fuchsia.recipe_testing.api import led_task_name

ONE_DAY = int(datetime.timedelta(days=1).total_seconds())
MAX_BUILD_AGE_SECONDS = int(datetime.timedelta(days=28).total_seconds())


class RecipeTestingTestApi(recipe_test_api.RecipeTestApi):
    def build_data(
        self,
        name,
        recipe,
        age_seconds=ONE_DAY,
        cl_cached=False,
        skip=False,
        num_log_entries=1,
    ):
        # This time is taken from the time recipe_engine module. I see no way
        # of getting it programmatically.
        curr_time = 1337000000
        end_time = curr_time - age_seconds

        build = build_pb2.Build(id=37, status=common_pb2.SUCCESS)
        build.end_time.seconds = end_time
        build.builder.builder = name
        build.input.properties["recipe"] = recipe
        cl = build.input.gerrit_changes.add()
        cl.host = "fuchsia-review.googlesource.com"
        cl.project = "fuchsia"

        result = self.m.buildbucket.simulated_search_results(
            [build], "get builders.{}.buildbucket.search".format(name)
        )

        if skip or age_seconds > MAX_BUILD_AGE_SECONDS:
            return result

        # Note that this is a simplification of the actual led intermediate
        # representation. The recipes shouldn't need to modify it directly.
        builder_data = {
            "recipe": recipe,
            "bb_id": build.id,
            "buildbucket": {
                "bbagent_args": {
                    "build": json_format.MessageToDict(
                        self.m.buildbucket.ci_build_message(priority=34500)
                    ),
                },
            },
        }
        result += self.step_data(
            "get builders.{}.led get-build".format(name),
            stdout=self.m.json.output(builder_data),
        )
        builder_data_with_name = builder_data.copy()
        builder_data_with_name["name"] = led_task_name(name)
        result += self.step_data(
            "get builders.{}.led edit".format(name),
            stdout=self.m.json.output(builder_data_with_name),
        )

        if recipe != "recipes" and not cl_cached:
            result += self.m.gitiles.log(
                "get builders.{}.log {}".format(name, cl.project),
                "A",
                n=num_log_entries,
            )

        return result

    def no_build(self, name):
        return self.m.buildbucket.simulated_search_results(
            [], "get builders.{}.buildbucket.search".format(name)
        )

    def affected_recipes_data(
        self,
        affected_recipes,
        recipe_files=None,
        changed_files=None,
        error=None,
        invalid_recipes=(),
        step_name="get_affected_recipes.recipes-analyze",
    ):
        if not recipe_files:
            recipe_files = ["foo", "fuchsia.py", "recipes.py", "sdk.expected"]
        res = self.step_data(
            "get_affected_recipes.ls-recipes",
            stdout=self.m.raw_io.output(
                "".join("{}\n".format(x) for x in recipe_files)
            ),
        )

        if not changed_files:
            changed_files = [
                "recipes/fuchsia.py",
                "recipes/foo",
                "recipes/non_expected_json_file.json",
                "recipe_modules/foo/examples/full.expected/bar.json",
                "recipe_modules/foo/examples/full.py",
                "recipe_modules/foo/test_api.py",
            ]
        res += self.step_data(
            "get_affected_recipes.git diff-tree",
            stdout=self.m.raw_io.output(
                "".join("{}\0".format(x) for x in changed_files)
            ),
        )

        output = {
            "recipes": list(affected_recipes),
            "error": error or "",
            "invalidRecipes": list(invalid_recipes),
        }
        retcode = -1 if error else 0
        res += self.step_data(step_name, self.m.json.output(output), retcode=retcode)

        return res

    def task_result(self, task_id, name, failed=False):
        return self.m.swarming.task_result(
            id=task_id,
            name="recipes-cq:%s" % name,
            state=None if not name else self.m.swarming.TaskState.COMPLETED,
            failure=failed,
        )
