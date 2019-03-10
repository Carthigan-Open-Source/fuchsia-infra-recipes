# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for automatically updating Flutter, flutter/engine, Skia and Dart."""

from collections import OrderedDict
import re

from recipe_engine.config import Enum, Single
from recipe_engine.recipe_api import Property

DEPS = [
    'infra/auto_roller',
    'infra/git',
    'infra/gitiles',
    'infra/jiri',
    'recipe_engine/buildbucket',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/python',
    'recipe_engine/raw_io',
    'recipe_engine/step',
    'recipe_engine/tempfile',
]

PROPERTIES = {
    'manifest':
        Property(kind=str, help='Jiri manifest to use', default='topaz/topaz'),
    'remote':
        Property(
            kind=str,
            help='Remote manifest repository',
            default='https://fuchsia.googlesource.com/integration'),
    'flutter_manifest':
        Property(
            kind=str, help='Jiri manifest for flutter',
            default='topaz/flutter'),
    'dart_manifest':
        Property(kind=str, help='Jiri manifest for dart', default='topaz/dart'),
    'dart_third_party_pkg_manifest':
        Property(
            kind=str,
            help='Jiri manifest for dart_third_party_pkg',
            default='topaz/dart_third_party_pkg'),
    'revision':
        Property(kind=str, help='flutter/flutter revision', default=''),
    'skia_manifest':
        Property(kind=str, help='Jiri manifest for skia', default='topaz/skia')
}

FLUTTER_NAME = 'external/github.com/flutter/flutter'
ENGINE_NAME = 'external/github.com/flutter/engine'
DART_SDK_NAME = 'dart/sdk'
SKIA_NAME = 'external/skia.googlesource.com/skia'

COMMIT_SUBJECT = """\
[roll] Update {deps}

{logs}

Test: CQ
"""

LOG_FORMAT = """\
{project} {old}..{new} ({count} commits)
{commits}
"""


def UpdateManifestProject(api, manifest, project_name, revision):
  """Updates the revision for a project in a manifest.

  Args:
    api (RecipeApi): Recipe API object.
    manifest (Path): Path to the Jiri manifest to update.
    project_name (str): Name of the project in the Jiri manifest to update.
    revision (str): SHA-1 hash representing the updated revision for
      project_name in the manifest.

  Returns:
    A formatted log string summarizing the updates as well as the project's
    remote property.
  """
  remote = api.jiri.read_manifest_element(
      manifest=manifest,
      element_type='project',
      element_name=project_name,
  ).get('remote')
  changes = api.jiri.edit_manifest(
      manifest=manifest,
      projects=[(project_name, revision)],
      test_data={
          'projects': [{
              'old_revision': 'abc123',
              'new_revision': 'def456'
          }],
      },
      name='jiri edit %s' % project_name,
  )
  if len(changes['projects']) == 0:
    api.step.active_result.presentation.step_text = 'manifest up-to-date, nothing to roll'
    return None, None
  old_rev = changes['projects'][0]['old_revision']
  new_rev = changes['projects'][0]['new_revision']
  log = api.gitiles.log(
      remote, '%s..%s' % (old_rev, new_rev), step_name='log %s' % project_name)
  formatted_log = LOG_FORMAT.format(
      project=project_name,
      old=old_rev[:7],
      new=new_rev[:7],
      count=len(log),
      commits='\n'.join([
          '{commit} {subject}'.format(
              commit=commit['id'][:7],
              subject=commit['message'].splitlines()[0],
          ) for commit in log
      ]),
  )
  return formatted_log, remote


def ExtractDependencyVersionFromDEPS(api, deps_path, dependency):
  """Extracts the dependency version from a flutter/engine's DEPS file.

  Args:
    api (RecipeApi): Recipe API object.
    deps_path (Path): A path to a DEPS file.
    manifest_path (Path): A path to the Jiri manifest to overwrite.
    dependency (str): The name of a dependency to extract from the DEPS file.
  """
  dependency_revision = '%s_revision' % dependency
  contents = api.file.read_text(
      name='read DEPS file for %s' % dependency,
      source=deps_path,
      test_data='\'%s\': \'abcdeabcdeabcdeabcdeabcdeabcdeabcdeabcde\'' %
      dependency_revision,
  )
  m = re.search(
      '\'%s\':\s*\'(?P<revision>[0-9a-f]{40})\'' % dependency_revision,
      contents)
  if not m:
    raise api.step.InfraFailure(
        'failed to find %s in DEPS' % dependency_revision)
  return m.group('revision')


def UpdatePkgManifest(api, dart_path, manifest_path):
  """Overwrites a dart third party package manifest.

  Args:
    api (RecipeApi): Recipe API object.
    dart_path (Path): A path to the dart/sdk repository.
    manifest_path (Path): A path to the Jiri manifest to overwrite.
  """
  api.python(
      name='update %s' % api.path.basename(manifest_path),
      script=dart_path.join('tools', 'create_pkg_manifest.py'),
      args=['-d', dart_path.join('DEPS'), '-o', manifest_path],
  )


def RollChanges(api, path, deps):
  """Rolls manifest changes in a git repository.

  Args:
    path (Path): Path to the git repository containing the changes to roll.
    deps (dict[str]str): A map of dependencies that were updated to
    a log string, summarizing the update.
  """
  # Generate the commit message.
  commit_message = COMMIT_SUBJECT.format(
      deps=', '.join(deps.keys()),
      logs='\n'.join(deps.itervalues()))

  # Land the changes.
  api.auto_roller.attempt_roll(
      gerrit_project='integration',
      repo_dir=api.path['start_dir'].join('integration'),
      commit_message=commit_message,
  )

def UpdateDeps(api, deps, manifest_repo, flutter_revision,
               flutter_manifest_path, dart_manifest_path,
               dart_third_party_pkg_manifest_path, skia_manifest_path):
    """Updates dart- and flutter-related dependencies to be reflected in the roll.

    This method makes local changes to a checked out manifest repo.

    Args:
      deps (OrderedDict): A dictionary mapping project name to a formatted log of
        the corresponding changes.
      manifest_repo (Path): A path to the repo of manifests.
      flutter_revision (str): The revision at which to checkout out flutter/flutter.
      flutter_manifest_path (Path): The path to the flutter manifest.
      dart_manifest_path (Path): The path to the dart manifest.
      dart_third_party_pkg_manifest_path (Path): The path to the manifest of
        dart's third-party dependencies.
    """
    # Set up a temporary sandbox directory to do the required manipulations to
    # roll flutter, flutter engine, and dart.
    with api.tempfile.temp_dir('sandbox-flutter-dart') as sandbox_dir:
      # Attempt to update the manifest with a new flutter revision.
      with api.step.nest('flutter/flutter'):
        flutter_log, flutter_remote = UpdateManifestProject(
            api=api,
            manifest=flutter_manifest_path,
            project_name=FLUTTER_NAME,
            revision=flutter_revision,
        )
        if not flutter_log:
          return
        deps[FLUTTER_NAME] = flutter_log

        # Get the flutter/flutter dependency on flutter/engine.
        flutter_path = sandbox_dir.join('flutter')
        api.git.checkout(
            url=flutter_remote,
            path=flutter_path,
            ref=flutter_revision,
        )
        engine_revision = api.file.read_text(
            name='read flutter engine version',
            source=flutter_path.join('bin', 'internal', 'engine.version'),
            test_data='xyz000',
        ).strip()

      # Attempt to update the manifest with a new engine revision.
      with api.step.nest('flutter/engine'):
        engine_log, engine_remote = UpdateManifestProject(
            api=api,
            manifest=flutter_manifest_path,
            project_name=ENGINE_NAME,
            revision=engine_revision,
        )
        if not engine_log:
          return
        deps[ENGINE_NAME] = engine_log

        # Get the flutter/engine dependency on Dart & Skia.
        engine_path = sandbox_dir.join('engine')
        api.git.checkout(
            url=engine_remote,
            path=engine_path,
            ref=engine_revision,
        )

      with api.step.nest('skia'):
        skia_revision = ExtractDependencyVersionFromDEPS(api,
                                                         engine_path.join('DEPS'),
                                                         'skia')
        skia_log, skia_remote = UpdateManifestProject(
            api=api,
            manifest=skia_manifest_path,
            project_name=SKIA_NAME,
            revision=skia_revision,
        )
        if skia_log:
          deps[SKIA_NAME] = skia_log

      with api.step.nest('dart sdk'):
        dart_revision = ExtractDependencyVersionFromDEPS(api,
                                                         engine_path.join('DEPS'),
                                                         'dart')
        dart_log, dart_remote = UpdateManifestProject(
            api=api,
            manifest=dart_manifest_path,
            project_name=DART_SDK_NAME,
            revision=dart_revision,
        )
        if not dart_log:
          return
        deps[DART_SDK_NAME] = dart_log

        # Get dart/sdk.
        dart_path = sandbox_dir.join('dart')
        api.git.checkout(
            url=dart_remote,
            path=dart_path,
            ref=dart_revision,
        )

      # Update the package manifests.
      with api.step.nest('dart third-party packages'):
        UpdatePkgManifest(
            api,
            dart_path=dart_path,
            manifest_path=dart_third_party_pkg_manifest_path,
        )

def RunSteps(api, manifest, remote, revision, dart_manifest, flutter_manifest,
             dart_third_party_pkg_manifest, skia_manifest):
  api.gitiles.ensure_gitiles()
  api.jiri.ensure_jiri()

  with api.context(infra_steps=True):
    api.jiri.init()
    api.jiri.import_manifest(
        manifest=manifest,
        remote=remote,
        name='integration',
    )
    api.jiri.update(run_hooks=False)

    flutter_revision = revision or api.buildbucket.build.input.gitiles_commit.id

    manifest_repo = api.path['start_dir'].join('integration')
    flutter_manifest_path = manifest_repo.join(*flutter_manifest.split('/'))
    dart_manifest_path = manifest_repo.join(*dart_manifest.split('/'))
    skia_manifest_path = manifest_repo.join(*skia_manifest.split('/'))
    dart_third_party_pkg_manifest_path = manifest_repo.join(
        *dart_third_party_pkg_manifest.split('/'))

    deps = OrderedDict()
    UpdateDeps(api, deps, manifest_repo, flutter_revision,
               flutter_manifest_path, dart_manifest_path,
               dart_third_party_pkg_manifest_path, skia_manifest_path)
    if len(deps) > 0:
      RollChanges(api, manifest_repo, deps)




def GenTests(api):
  project_names = {
    'flutter/flutter': FLUTTER_NAME,
    'flutter/engine': ENGINE_NAME,
    'skia': SKIA_NAME,
    'dart sdk': DART_SDK_NAME,
  }
  noop_edit = lambda name: api.step_data(
      '%s.jiri edit %s' % (name, project_names[name]),
      api.json.output({'projects': []}),
  )
  log_data = lambda name: api.gitiles.log(
      '%s.log %s' % (name, project_names[name]), 'A')

  flutter_check_data = api.jiri.read_manifest_element(
      api=api,
      manifest='topaz/flutter',
      element_name=FLUTTER_NAME,
      element_type='project',
      test_output={
          'remote': 'https://fuchsia.googlesource.com/third_party/flutter',
      },
      nesting='flutter/flutter')
  flutter_log_data = log_data('flutter/flutter')

  engine_check_data = api.jiri.read_manifest_element(
      api=api,
      manifest='topaz/flutter',
      element_name=ENGINE_NAME,
      element_type='project',
      test_output={
          'remote': 'https://fuchsia.googlesource.com/third_party/flutter',
      },
      nesting='flutter/engine')
  engine_log_data = log_data('flutter/engine')

  dart_sdk_check_data = api.jiri.read_manifest_element(
      api=api,
      manifest='topaz/dart',
      element_name=DART_SDK_NAME,
      element_type='project',
      test_output={
          'remote': 'https://fuchsia.googlesource.com/third_party/dart',
      },
      nesting='dart sdk')
  dart_sdk_log_data = log_data('dart sdk')

  skia_check_data = api.jiri.read_manifest_element(
      api=api,
      manifest='topaz/skia',
      element_name=SKIA_NAME,
      element_type='project',
      test_output={
          'remote': 'https://fuchsia.googlesource.com/third_party/skia',
      },
      nesting='skia')
  skia_log_data = log_data('skia')

  # yapf: disable
  yield (api.test('noop roll') +
         api.properties(revision='abc123') +
         flutter_check_data +
         noop_edit('flutter/flutter'))

  yield (api.test('flutter/flutter only') +
         api.properties(revision='abc123') +
         flutter_check_data + flutter_log_data +
         engine_check_data +
         noop_edit('flutter/engine') +
         api.step_data('check if done (0)', api.auto_roller.success()))

  yield (api.test('flutter/flutter and flutter/engine') +
         api.properties(revision='abc123') +
         flutter_check_data + flutter_log_data +
         engine_check_data + engine_log_data +
         dart_sdk_check_data +
         noop_edit('dart sdk') +
         skia_check_data +
         noop_edit('skia') +
         api.step_data('check if done (0)', api.auto_roller.success()))

  yield (api.test('flutter/flutter, flutter/engine and skia') +
         api.properties(revision='abc123') +
         flutter_check_data + flutter_log_data +
         engine_check_data + engine_log_data +
         dart_sdk_check_data +
         noop_edit('dart sdk') +
         skia_check_data + skia_log_data +
         api.step_data('check if done (0)', api.auto_roller.success()))

  yield (api.test('cannot find dart version') +
         api.properties(revision='abc123') +
         flutter_check_data + flutter_log_data +
         engine_check_data + engine_log_data +
         skia_check_data + skia_log_data +
         api.step_data('dart sdk.read DEPS file for dart', api.raw_io.output_text('stuff')))

  yield (api.test('flutter/flutter, flutter/engine, and dart') +
         api.properties(revision='abc123') +
         flutter_check_data + flutter_log_data +
         engine_check_data + engine_log_data +
         dart_sdk_check_data + dart_sdk_log_data +
         skia_check_data +
         noop_edit('skia') +
         api.step_data('check if done (0)', api.auto_roller.success()))

  yield (api.test('flutter/flutter, flutter/engine, skia and dart') +
         api.properties(revision='abc123') +
         flutter_check_data + flutter_log_data +
         engine_check_data + engine_log_data +
         dart_sdk_check_data + dart_sdk_log_data +
         skia_check_data + skia_log_data +
         api.step_data('check if done (0)', api.auto_roller.success()))

  yield (api.test('no revision') +
         flutter_check_data + flutter_log_data +
         engine_check_data + engine_log_data +
         dart_sdk_check_data + dart_sdk_log_data +
         skia_check_data + skia_log_data +
         api.step_data('check if done (0)', api.auto_roller.success()) +
         api.buildbucket.ci_build(revision='321abc'))
  # yapf: enable
