# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_test_api


class CheckoutTestApi(recipe_test_api.RecipeTestApi):
    def test(
        self,
        name,
        tryjob=True,
        properties=None,
        status="success",
        source_info=None,
    ):
        """Creates a CheckoutApi test case.

        Args:
            name (str): The name of this test case.
            properties: Recipe properties. These will overwrite any defaults.
            patchfile (Dict): JSON object representing the contents of a patchfile.
              If unset, no patchfile will be present in this test.
            status (str): One of 'success' (default), 'failure', or
              'infra_failure'. The result of the test case will be required to
              match this.
            source_info (dict): jiri source info.
        """
        if not properties:
            properties = dict()

        project = properties.get("project", "fuchsia")

        # Create return value.
        ret = self.m.status_check.test(name, status=status)

        # Overwrite default properties with input properties.
        ret += self.m.properties(**properties)

        # Set buildbucket properties.
        git_repo = "https://fuchsia.googlesource.com/" + project
        if tryjob:
            ret += self.m.buildbucket.try_build(
                project=project,
                git_repo=git_repo,
                bucket=properties.get("bucket", "try"),
            )
        else:
            ret += self.m.buildbucket.ci_build(
                project=project,
                git_repo=git_repo,
                bucket=properties.get("bucket", "ci"),
            )

        if source_info is not None:
            ret += self.step_data(
                "checkout.source-info",
                self.m.json.output(source_info),
            )

        return ret

    def patchfile(self, data):
        """Mock a patches.json file."""
        return self.step_data("checkout.read patches.json", self.m.file.read_json(data))
