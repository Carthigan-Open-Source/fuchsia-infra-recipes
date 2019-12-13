# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for running a specified script from a given repo."""

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/git",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = {
    'script':
        Property(
            kind=str,
            help='Relative path to the script to run',
        ),
    'repo':
        Property(
            kind=str,
            help='URL of the repo containing the script',
            default=None,
        ),
}


def RunSteps(api, script, repo):
  commit = api.buildbucket.build_input.gitiles_commit

  if not repo:
    if commit.host and commit.project:
      repo = 'https://%s/%s' % (commit.host, commit.project)
    else:  # pragma: no cover
      raise api.step.InfraFailure(
          "'repo' property must be set if build input doesn't specify commit")

  repo_name = repo.split('/')[-1]
  checkout_dir = api.path['start_dir'].join(repo_name)

  with api.step.nest('checkout'), api.context(infra_steps=True):
    api.git.checkout(repo, path=checkout_dir, ref=commit.id)

  with api.context(cwd=checkout_dir):
    api.step('run %s' % script, [script])


def GenTests(api):
  ci_build = api.buildbucket.ci_build(
      git_repo='https://fuchsia.googlesource.com/foo')

  # yapf: disable
  yield (
      api.status_check.test('basic')
      + api.properties(script='run-tests.sh')
      + ci_build
  )

  yield (
      api.status_check.test('failed_tests', status='failure')
      + api.properties(script='run-tests.sh')
      + ci_build
      + api.step_data('run run-tests.sh', retcode=1)
  )
  # yapf: enable
