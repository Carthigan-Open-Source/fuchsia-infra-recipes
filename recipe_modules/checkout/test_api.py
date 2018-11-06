# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_test_api


class CheckoutTestApi(recipe_test_api.RecipeTestApi):

  def test(self, name, properties=None, patchfile=None):
    """Creates a CheckoutApi test case

    Args:
        name (str): The name of this test case.
        properties: Recipe properties. These will overwrite any defaults.
        patchfile (Dict): JSON object representing the contents of a patchfile.  If unset,
          no patchfile will be present in this test.
    """
    final_properties = dict()

    # Set buildbucket properties.
    if not properties:
      properties = dict()
    tryjob = properties.get('tryjob', False)
    project = properties.get('project', 'garnet')
    final_properties.update(
        self._buildbucket_properties(
            project=project,
            tryjob=tryjob,
        ))

    # Create return value.
    ret = super(CheckoutTestApi, self).test(name)

    # Add test patchfile if specified.
    if patchfile is not None:
      patchfile_path = self.m.path['start_dir'].join(project, 'patches.json')
      ret += self.m.path.exists(patchfile_path)
      ret += self.step_data('read patches-json', self.m.json.output(patchfile))

    # Overwrite default properties with input properties.
    final_properties.update(properties)

    if tryjob:
      ret += self.m.properties.tryserver(**final_properties)
    else:
      ret += self.m.properties(**final_properties)

    return ret

  def _buildbucket_properties(self,
                              bucket='###buildbucket-bucket###',
                              builder='###buildbucket-builder###',
                              project='###buildbucket-project###',
                              tryjob=False):
    """Returns input Recipe property json that would normally be specified as
        $recipe_engine/buildbucket properties.  These should be passed as test properties:

        Example:
            props = {
                '$recipe_engine/buildbucket': self.m.checkout.buildbucket_properties()
            }

            self.m.properties(**props)
        """
    input = self._gitiles_commit(project)
    if tryjob:
      input = self._gerrit_changes(project)

    return {
        '$recipe_engine/buildbucket': {
            'build': {
                'builder': {
                    'bucket': bucket,
                },
                'id': '5555555555',
                'project': project,
                'tags': ['builder:%s' % builder],
                'input': input
            },
        }
    }

  def _gerrit_changes(self, project):
    return {
        'gerrit_changes': [{
            'host': 'fuchsia-review.googlesource.com',
            'project': project,
            'change': 100,
            'patchset': 5,
        },]
    }

  def _gitiles_commit(self, project):
    return {
        'gitiles_commit': {
            'host': 'fuchsia.googlesource.com',
            'project': project,
            'ref': 'refs/heads/master',
            'id': 'a1b2c3',
        }
    }
