# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for comparing performance between two revisions of Fuchsia."""

from recipe_engine.config import Enum, List
from recipe_engine.recipe_api import Property

TARGETS = ['arm64', 'x64']

BUILD_TYPES = ['debug', 'release', 'thinlto', 'lto']

DEVICES = ['QEMU', 'Intel NUC Kit NUC6i3SYK', 'Intel NUC Kit NUC7i5DNHE', 'Khadas Vim2 Max',]

DEPS = [
    'infra/build',
    'infra/checkout',
    'infra/fuchsia',
    'recipe_engine/buildbucket',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/python',
    'recipe_engine/raw_io',
    'recipe_engine/step',
    'recipe_engine/time',
]

PROPERTIES = {
    'project':
        Property(kind=str, help='Jiri remote manifest project', default=None),
    'manifest':
        Property(kind=str, help='Jiri manifest to use'),
    'remote':
        Property(kind=str, help='Remote manifest repository'),
    'repo':
        Property(kind=str, help='Repo to checkout, build, and test', default=None),
    'target':
        Property(kind=Enum(*TARGETS), help='Target to build'),
    'build_type':
        Property(
            kind=Enum(*BUILD_TYPES), help='The build type', default='debug'),
    'packages':
        Property(kind=List(basestring), help='Packages to build', default=[]),
    'variants':
        Property(
            kind=List(basestring),
            help='--variant arguments to GN in `select_variant`',
            default=[]),
    'gn_args':
        Property(
            kind=List(basestring), help='Extra args to pass to GN', default=[]),
    'ninja_targets':
        Property(
            kind=List(basestring),
            help='Extra target args to pass to ninja',
            default=[]),
    'board':
        Property(kind=str, help='Board to build', default=None),
    'product':
        Property(kind=str, help='Product to build', default=None),
}


def GitRevParse(api, desc, repo_path, rev):
  with api.context(cwd=api.path['start_dir'].join(repo_path)):
    result = api.step(desc, ['git', 'rev-parse', rev],
                      stdout=api.raw_io.output())
    return result.stdout.strip()


def GitCheckout(api, repo_path, rev):
  with api.context(cwd=api.path['start_dir'].join(repo_path)):
    api.step('git checkout', ['git', 'checkout', rev])


# Run "git log" on the repo of the change being tested, to list the most
# recent commits there.  This is to help developers debug the bot run and
# understand what it is testing.  The change will often be rebased onto
# tip-of-tree; the step records what the change was rebased onto.
def GitLog(api, repo_path):
  with api.context(cwd=api.path['start_dir'].join(repo_path)):
    api.step('git log for debugging', ['git', 'log', '--max-count=10'])


def RunSteps(api, project, manifest, remote, repo, target, build_type, packages,
             variants, gn_args, ninja_targets, board, product):
  checkout = api.checkout.deprecated_fuchsia_checkout(
      path=api.path['start_dir'],
      build=api.buildbucket.build,
      manifest=manifest,
      remote=remote,
      project=project,
  )

  snapshot_target = 'obj/build/images/system.snapshot'
  ninja_targets = list(ninja_targets)
  ninja_targets.append(snapshot_target)

  def TestVersion(before_or_after, git_rev):
    with api.step.nest(before_or_after):
      GitCheckout(api, repo, git_rev)
      build = api.build.deprecated_build(
          build_dir=api.path['start_dir'].join('out'),
          checkout=checkout,
          target=target,
          build_type=build_type,
          packages=packages,
          variants=variants,
          gn_args=gn_args,
          ninja_targets=ninja_targets,
          board=board,
          product=product,
      )
      snapshot_file = build.fuchsia_build_dir.join(snapshot_target)
      copied_file = api.path['start_dir'].join(before_or_after)
      api.step('copy results', ['cp', snapshot_file, copied_file])
      # Copy the results data into the logs.
      api.step('results', ['cat', snapshot_file])
      return copied_file

  rev_before = GitRevParse(api, 'get "before" revision', repo, 'HEAD^')
  rev_after = GitRevParse(api, 'get "after" revision', repo, 'HEAD')
  GitLog(api, repo)
  file_before = TestVersion('before', rev_before)
  file_after = TestVersion('after', rev_after)
  # Runs with the checkout in the "after" state.
  perfcompare_tool = api.path['start_dir'].join(
      'garnet/bin/perfcompare/perfcompare.py')
  api.python('compare "before" and "after" results',
             perfcompare_tool, ['compare_sizes', file_before, file_after])


def GenTests(api):
  yield api.fuchsia.test(
      'successful_run',
      properties=dict(
        run_tests=False,
      ),
    )
