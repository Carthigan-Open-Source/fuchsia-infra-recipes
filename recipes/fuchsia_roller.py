# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for rolling Fuchsia layers into upper layers."""

from urlparse import urlparse

from recipe_engine.config import Enum, List
from recipe_engine.recipe_api import Property

# ROLL_TYPES lists the types of rolls we can perform on the target manifest.
# * 'import': An <import> tag will be updated.
# * 'project': A <project> tag will be updated.
ROLL_TYPES = ['import', 'project']

DEPS = [
    'fuchsia/auto_roller',
    'fuchsia/buildbucket_util',
    'fuchsia/gerrit',
    'fuchsia/gitiles',
    'fuchsia/jiri',
    'recipe_engine/buildbucket',
    'recipe_engine/cipd',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/python',
    'recipe_engine/step',
]

PROPERTIES = {
    'project':
        Property(kind=str, help='Jiri remote manifest project', default=None),
    'manifest':
        Property(kind=str, help='Jiri manifest to use'),
    'remote':
        Property(kind=str, help='Remote manifest repository'),
    'roll_type':
        Property(
            kind=Enum(*ROLL_TYPES),
            help='The type of roll to perform',
            default='import'),
    'import_in':
        Property(
            kind=str, help='Path to the manifest to edit relative to $project'),
    'import_from':
        Property(
            kind=str,
            help='Name of the <project> or <import> to edit in $import_in'),
    'revision':
        Property(kind=str, help='Revision', default=None),
    'lockfiles':
        Property(
            kind=List(str),
            default=(),
            help=('The list of lockfiles to update in '
                  '"${manifest}=${lockfile}" format')),
    # TODO: delete this property after we have full lockfile support in
    # integration repo
    'enforce_locks':
        Property(
            kind=bool,
            default=False,
            help='Whether to enforce locks from lockfiles'),
    'force_submit':
        Property(
            kind=bool,
            default=False,
            help='Whether to force-submit the change, bypassing CQ'),
    'dry_run':
        Property(
            kind=bool,
            default=False,
            help=('Whether to dry-run the auto-roller (CQ+1 and abandon the '
                  'change)')),
    'commit_divider':
        Property(
            kind=str,
            default='',
            help=('Line of text to divide the commit header and body from the '
                  'footers')),
    'send_comment':
        Property(
            kind=bool,
            default=True,
            help='Whether to comment on the rolled commits once roll is complete'
        ),
    'owners':
        Property(
            kind=List(str),
            default=(),
            help=('The owners responsible for watching this roller '
                  '(example: "username@google.com").')),
    'tree_status_host':
        Property(
            kind=str,
            default='',
            help=('If set, after a failed roll the roller will close the tree '
                  'hosted here (e.g. "fuchsia-stem-status.appspot.com")')),
    # It's not great that we pass around the password in plain text. If this
    # ever becomes an issue, we can start using the builder service account to
    # authenticate with the status page via proper Oauth.
    'tree_status_password':
        Property(
            kind=str,
            default='',
            help='The password to use for closing the tree'),
    # The full name of the monorail CIPD package is private so we have to pass
    # it in as a property.
    'monorail_cipd_package':
        Property(
            kind=str,
            default='',
            help='Name of the CIPD package for the monorail CLI'),
    'tree_closure_bug_components':
        Property(
            kind=list,
            default=(),
            help='Components to set for the monorail tree closure bug'),
}

TREE_CLOSURE_BUG_TEXT = """\
The tree was automatically closed because this {project} roll failed: {cl_url}

Tree status: {tree_status_url}"""

COMMIT_MESSAGE = """[roll] Roll {header}
{body}
{divider}
{cq_tags}
{comment_footers}"""

COMMIT_HEADER = """{project} {old}..{new} ({count} commits)"""
SINGLE_COMMIT_HEADER = """{project} {original_header}"""
SINGLE_COMMIT_BODY = """{original_body}
Original-Revision: {original_revision}"""

CQ_TAGS = """Cq-Cl-Tag: roller-builder:{builder}
Cq-Cl-Tag: roller-bid:{build_id}
CQ-Do-Not-Cancel-Tryjobs: true"""

# These footers must be set for the roll_comment recipe to be able to comment
# on the rolled CLs.
COMMENT_FOOTERS = """Rolled-Repo: {repo}
Rolled-Commits: {old}..{new}"""

# If we're embedding the original commit message, prepend 'Original-' to lines
# which begin with these tags.
ESCAPE_TAGS = [
    'Reviewed-on:',
    'Bug:',
    'Fixed:',
]
# If we're embedding the original commit message, remove lines which contain
# these tags.
FILTER_TAGS = [
    'Change-Id:',
    'Reviewed-by:',
    'Signed-off-by:',
    'Acked-by:',
    'CC:',
    'Tested-by:',
    'Commit-Queue:',
    'Testability-Review:',
    'API-Review:',
]


def sso_to_https(remote):
  """Transform a url of SSO scheme to its associated https version """
  if not remote or 'sso://' not in remote:
    return remote
  url = urlparse(remote)
  # Note that url.path contains a leading '/'.
  return 'https://%s.googlesource.com%s' % (url.netloc, url.path)


def write_commit_message(api, log, roll_from_repo, import_from, old_rev,
                         new_rev, origin_host, commit_divider, send_comment):
  current_host = api.gerrit.host
  if origin_host:
    # change gerrit host to get change details from correct host
    api.gerrit.host = origin_host

  commit_lines = []

  with api.step.nest('get gerrit change numbers'):
    for commit in log:
      commit_label = commit['id'][:7]

      if origin_host:
        step = api.gerrit.change_details(
            'change details for %s' % commit_label,
            commit['id'],
            test_data=api.json.test_api.output({'_number': 12345}),
            ok_ret=(0, 1),
        )
        if step.retcode == 0:
          change = step.json.output
          # url.path contains a leading '/'.
          project_repo = urlparse(roll_from_repo).path
          commit_label = '{label}:{gerrit_host}/c{project_repo}/+/{change_number}'.format(
              label=commit_label,
              gerrit_host=origin_host.rstrip('/'),
              project_repo=project_repo,
              change_number=str(change['_number']))
      commit_lines.append('{commit} {subject}'.format(
          commit=commit_label,
          subject=commit['message'].splitlines()[0],
      ))

  # reset host
  api.gerrit.host = current_host

  # If we're rolling a single change, replace the roll header and body with
  # a sanitized version of the original change's commit message.
  if len(log) == 1:
    commit = log[0]
    message_lines = commit['message'].splitlines()
    message_lines = _sanitize_lines(message_lines)
    header = SINGLE_COMMIT_HEADER.format(
        project=import_from,
        original_header=message_lines[0],
    )
    body = SINGLE_COMMIT_BODY.format(
        original_body='\n'.join(message_lines[1:]),
        original_revision=commit['id'],
    )
  else:
    header = COMMIT_HEADER.format(
        project=import_from,
        old=old_rev[:7],
        new=new_rev[:7],
        count=len(log),
    )
    body = '\n' + '\n'.join(commit_lines)

  cq_tags = CQ_TAGS.format(
      builder=api.buildbucket.builder_name,
      build_id=api.buildbucket_util.id,
  )

  comment_footers = ''
  if send_comment:
    comment_footers = COMMENT_FOOTERS.format(
        # For some reason gitiles occasionally considers 7-character hashes for
        # fuchsia.git to be ambiguous, so we use longer ones here (see
        # http://b/148289050).
        old=old_rev[:14],
        new=new_rev[:14],
        repo=roll_from_repo,
    )

  message = COMMIT_MESSAGE.format(
      header=header,
      body=body,
      divider=commit_divider,
      cq_tags=cq_tags,
      comment_footers=comment_footers,
  )
  return message


def _sanitize_lines(lines):
  """Sanitize lines of a commit message.

  Prepend 'Original-' to lines which begin with ESCAPE_TAGS.
  Filter out lines which begin with FILTER_TAGS.
  """
  return [
      'Original-' + line if any((line.startswith(tag)
                                 for tag in ESCAPE_TAGS)) else line
      for line in lines
      if not any((tag in line for tag in FILTER_TAGS))
  ]


def _close_tree(api, tree_hostname, password, message):
  api.python('close tree', api.resource('tree_status.py'), [
      tree_hostname,
      'set',
      message,
      '--username',
      api.buildbucket.builder_name,
      '--password',
      password,
  ])


def _is_tree_closed(api, tree_hostname):
  step = api.python(
      'current tree status',
      api.resource('tree_status.py'), [tree_hostname, 'get'],
      stdout=api.json.output())
  status = step.stdout
  step.presentation.step_text = status['general_state']
  step.presentation.links[tree_hostname] = 'https://%s' % tree_hostname
  return status['general_state'] == 'closed'


def _file_bug(api, monorail_cipd_package, title, description, components):
  """Every tree closure needs a tracking bug linked from the tree status."""
  with api.step.nest('ensure monorail'):
    cipd_dir = api.path['start_dir'].join('cipd')
    pkgs = api.cipd.EnsureFile()
    pkgs.add_package(monorail_cipd_package, 'latest')
    api.cipd.ensure(cipd_dir, pkgs)
  args = [
      cipd_dir.join('monorail'),
      'new-issue',
      '-summary',
      title,
      '-description',
      description,
  ]
  for component in components:
    args.extend(['-component', component])
  step = api.step(
      'create monorail bug',
      args,
      stdout=api.json.output(),
      step_test_data=lambda: api.json.test_api.output_stream({'id': 605}),
  )
  bug_id = step.stdout['id']
  bug_link = 'http://fxb/%d' % bug_id
  step.presentation.links['monorail link'] = bug_link
  return bug_link


# This recipe has two 'modes' of operation: production and dry-run. Which mode
# of execution should be used is dictated by the 'dry_run' property.
#
# The purpose of dry-run mode is to test the auto-roller end-to-end. This is
# useful because now we can have an auto-roller in staging, and we can block
# updates behind 'dry_run' as a sort of feature gate. It is passed to
# api.auto_roller.attempt_roll() which handles committing changes.
def RunSteps(api, project, manifest, remote, roll_type, import_in, import_from,
             revision, lockfiles, enforce_locks, force_submit, dry_run,
             commit_divider, send_comment, owners, tree_status_host,
             tree_status_password, monorail_cipd_package,
             tree_closure_bug_components):
  with api.context(infra_steps=True):
    if owners:
      owners_step = api.step('owners', None)
      owners_step.presentation.step_summary_text = ', '.join(owners)

    with api.step.nest('checkout'):
      api.jiri.init(use_lock_file=enforce_locks)
      api.jiri.import_manifest(manifest, remote, name=project)
      api.jiri.update(run_hooks=False)

    project_dir = api.path['start_dir'].join(*project.split('/'))
    with api.step.nest('edit manifest'), api.context(cwd=project_dir):
      # Read the remote URL of the repo we're rolling from.
      origin_manifest_element = api.jiri.read_manifest_element(
          manifest=import_in,
          element_type=roll_type,
          element_name=import_from,
      )

      roll_from_repo = sso_to_https(origin_manifest_element.get('remote'))

      if not revision:
        revision = api.gitiles.refs(roll_from_repo).get('refs/heads/master',
                                                        None)

      # Determine whether to update manifest imports or projects.
      if roll_type == 'import':
        updated_section = 'imports'
        imports = [(import_from, revision)]
        projects = None
      elif roll_type == 'project':
        updated_section = 'projects'
        imports = None
        projects = [(import_from, revision)]

      changes = api.jiri.edit_manifest(
          import_in, projects=projects, imports=imports)
      for lock_entry in lockfiles:
        fields = lock_entry.split('=')
        manifest = fields[0]
        lock = fields[1]
        api.jiri.resolve(local_manifest=True, output=lock, manifests=[manifest])

      if not changes[updated_section]:
        api.step.active_result.presentation.step_text = 'manifest up-to-date, nothing to roll'
        return
      old_rev = changes[updated_section][0]['old_revision']
      new_rev = changes[updated_section][0]['new_revision']

      # Fail if the remote URL is missing
      if not roll_from_repo:
        raise api.step.StepFailure('%s missing remote= attribute' % import_from)

      # After rolling the commit, re-update and emit a source manifest.
      # Emitting a source manifest is necessary for luci-notify to be able to
      # pick up on a checkout diff, allowing it to notify the blamelist across
      # the whole checkout. Note that we need to say "local_manifest=True"
      # because otherwise jiri won't use the pin we just updated in the jiri
      # update, so the emitted source manifest won't contain the updated pin.
      #
      # Note that local_manifest=True only works in this way if the pin we're
      # updating is for the same manifest that we originally pulled from (i.e.
      # the manifest property) since otherwise the manifest update  will just
      # get ignored and jiri will error (it will never overwrite a dirty
      # repository).
      api.jiri.update(run_hooks=False, local_manifest=True)
      api.jiri.emit_source_manifest()

    # Get the commit history and generate a commit message.
    log = api.gitiles.log(
        roll_from_repo, '%s..%s' % (old_rev, new_rev), step_name='log')

    commit_message = write_commit_message(
        api,
        log=log,
        roll_from_repo=roll_from_repo,
        import_from=import_from,
        old_rev=old_rev,
        new_rev=new_rev,
        origin_host=origin_manifest_element.get('gerrithost'),
        commit_divider=commit_divider,
        send_comment=send_comment,
    )

    # If we're rolling a single commit, override the author with the original
    # change's author, except prepend fuchsia.infra.roller. onto the email
    # domain, so we don't truly attribute the change to the author.
    author_override = None
    if len(log) == 1:
      author_override = log[0]['author']
      username, domain = author_override['email'].split('@')
      author_override['email'] = '%s@fuchsia.infra.roller.%s' % (username,
                                                                 domain)

    # Land the changes.
    change = api.auto_roller.attempt_roll(
        gerrit_project=project,
        repo_dir=project_dir,
        commit_message=commit_message,
        force_submit=force_submit,
        author_override=author_override,
        dry_run=dry_run,
        raise_on_failure=False,
    )
    cq_failed = (change.cq_result == api.auto_roller.CQResult.FAILURE)
    if cq_failed and tree_status_host and not dry_run:
      if not _is_tree_closed(api, tree_status_host):
        bug_description = TREE_CLOSURE_BUG_TEXT.format(
            project=change.project,
            cl_url=change.public_url,
            tree_status_url='https://%s' % tree_status_host,
        )
        link = change.public_url
        # TODO(olivernewman): Stop filing bugs from the roller after the tree
        # status page is able to file its own bugs.
        if monorail_cipd_package:
          link = _file_bug(
              api,
              monorail_cipd_package,
              title='Tree closed automatically for %s' % change.public_url,
              description=bug_description,
              components=tree_closure_bug_components,
          )
        message = 'Tree is closed, failed roll: %s' % link
        _close_tree(api, tree_status_host, tree_status_password, message)

    change.raise_if_failed()


# yapf: disable
def GenTests(api):
  # Mock step data intended to be substituted as the result of the first check
  # during polling. It indicates a success, and should end polling.
  success_step_data = api.auto_roller.success_step_data()

  # Test when the incoming revision is missing.
  yield (api.test('missing_revision') +
      # Set test input properties.
      api.properties(project='garnet',
                     manifest='manifest/garnet',
                     remote='https://fuchsia.googlesource.com/garnet',
                     import_in='manifest/third_party',
                     import_from='zircon',
                     owners=['nobody@google.com', 'noreply@google.com']) +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='zircon',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'https://fuchsia.googlesource.com/zircon'}) +
      api.gitiles.refs('edit manifest.refs', (
          'refs/heads/master', 'fc4dc762688d2263b254208f444f5c0a4b91bc07')) +
      api.gitiles.log('log', 'A', add_change_id=True) + success_step_data +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='zircon',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'https://fuchsia.googlesource.com/zircon'}))

  # Test when the project to roll from is missing a 'remote' manifest attribute.
  yield (api.test('missing_manifest_project_remote') +
      # Set test input properties.
      api.properties(project='garnet',
                     manifest='manifest/garnet',
                     remote='https://fuchsia.googlesource.com/garnet',
                     import_in='manifest/third_party',
                     roll_type='project',
                     import_from='cobalt',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07') +
      # Generate step data. Mock a call to JiriApi.read_manifest_element.
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='cobalt',
          element_type='project',
          nesting='edit manifest',
          test_output={}))

  # Test when the import to roll from is missing a 'remote' manifest attribute.
  yield (api.test('missing_manifest_import_remote') +
      api.properties(project='garnet',
                     manifest='manifest/garnet',
                     remote='https://fuchsia.googlesource.com/garnet',
                     import_in='manifest/garnet',
                     roll_type='import',
                     import_from='zircon',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07') +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='zircon',
          element_type='import',
          nesting='edit manifest',
          test_output={}))

  # Test rolling a project instead of an import.
  yield (api.test('cobalt_project') +
      api.properties(project='garnet',
                     manifest='manifest/garnet',
                     remote='https://fuchsia.googlesource.com/garnet',
                     import_in='manifest/third_party',
                     roll_type='project',
                     import_from='cobalt',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07') +
      api.gitiles.log('log', 'A', add_change_id=True) + success_step_data +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='cobalt',
          element_type='project',
          nesting='edit manifest',
          test_output={
              'remote': 'https://cobalt-analytics.googlesource.com/config'
          }))

  # Test a successful roll of zircon into garnet.
  yield (api.test('zircon') +
      api.properties(project='garnet',
                     manifest='manifest/garnet',
                     import_in='manifest/garnet',
                     import_from='zircon',
                     remote='https://fuchsia.googlesource.com/garnet',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07') +
      api.gitiles.log('log', 'A', add_change_id=True) + success_step_data +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='zircon',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'https://fuchsia.googlesource.com/zircon'}))

  # Test a successful single-commit roll.
  yield (api.test('single_commit') +
      api.properties(project='garnet',
                     manifest='manifest/garnet',
                     import_in='manifest/garnet',
                     import_from='zircon',
                     remote='https://fuchsia.googlesource.com/garnet',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07',
                     commit_divider='BEGIN_FOOTER') +
      api.gitiles.log(
          'log', 'A', n=1, add_change_id=True,
          extra_footers={'Reviewed-by': 'reviewer@foo.com',
                         'Reviewed-on': 'https://fuchsia-review.googlesource.com/garnet',
                         'Tested-by': 'tester@foo.com',
                         'Signed-off-by': 'signer@foo.com',
                         'CC': 'watcher@foo.com',
                         'Commit-Queue': 'committer@foo.com',
                         'Testability-Review': 'reviewer@foo.com',
                         'API-Review': 'reviewer@foo.com',
                         'Bug': '12345',
                         'Fixed': '12345'}) +
      success_step_data +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='zircon',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'https://fuchsia.googlesource.com/zircon',
                       'gerrithost': 'https://origin-host-review.googlesource.com'}))

  # Test a successful roll of zircon into garnet.
  yield (api.test('roll_from_non_https_remote') +
      api.properties(project='garnet',
                     manifest='manifest/garnet',
                     import_in='manifest/garnet',
                     import_from='third_party/foo',
                     remote='https://fuchsia.googlesource.com/garnet',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07') +
      api.gitiles.log('log', 'A', add_change_id=True) + success_step_data +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='third_party/foo',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'sso://host/foo'}))

  # Test a no-op roll of zircon into garnet.
  yield (api.test('zircon-noop') +
      api.properties(project='garnet',
                     manifest='manifest/garnet',
                     import_in='manifest/garnet',
                     import_from='zircon',
                     remote='https://fuchsia.googlesource.com/garnet',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07') +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='zircon',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'https://fuchsia.googlesource.com/zircon'}) +
      api.step_data('edit manifest.jiri edit',
                    api.json.output({'imports': []})))

  # Test a successful roll of garnet into peridot.
  yield (api.test('garnet') +
      api.properties(project='peridot',
                     manifest='manifest/peridot',
                     import_in='manifest/peridot',
                     import_from='garnet',
                     remote='https://fuchsia.googlesource.com/peridot',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07') +
      api.gitiles.log('log', 'A', add_change_id=True) + success_step_data +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='garnet',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'https://fuchsia.googlesource.com/garnet'}))

  # Test a successful roll of peridot into topaz.
  yield (api.test('peridot') +
      api.properties(project='topaz',
                     manifest='manifest/topaz',
                     import_in='manifest/topaz',
                     import_from='peridot',
                     remote='https://fuchsia.googlesource.com/topaz',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07') +
      api.gitiles.log('log', 'A', add_change_id=True) + success_step_data +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='peridot',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'https://fuchsia.googlesource.com/peridot'}))

  # Test a dry-run of the auto-roller for rolling zircon into garnet. We
  # substitute in mock data for the first check that the CQ dry-run completed by
  # unsetting the CQ label to indicate that the CQ dry-run finished.
  yield (api.test('zircon_dry_run') +
      api.properties(project='garnet',
                     manifest='manifest/garnet',
                     import_in='manifest/garnet',
                     import_from='zircon',
                     remote='https://fuchsia.googlesource.com/garnet',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07',
                     dry_run=True) +
      api.gitiles.log('log', 'A', add_change_id=True) +
      api.auto_roller.dry_run_step_data() +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='zircon',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'https://fuchsia.googlesource.com/zircon'}))

  # Test a successful roll of peridot into topaz with lockfile.
  yield (api.test('peridot_with_lockfile') +
      api.properties(project='topaz',
                     manifest='manifest/topaz',
                     import_in='manifest/topaz',
                     import_from='peridot',
                     remote='https://fuchsia.googlesource.com/topaz',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07',
                     lockfiles=['manifest/topaz=jiri.lock']) +
      api.gitiles.log('log', 'A', add_change_id=True) + success_step_data +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='peridot',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'https://fuchsia.googlesource.com/peridot'}))

  # Test a successful roll without sending a comment once the roll is complete.
  yield (api.test('zircon_no_comment') +
      api.properties(project='garnet',
                     manifest='manifest/garnet',
                     import_in='manifest/garnet',
                     import_from='zircon',
                     remote='https://fuchsia.googlesource.com/garnet',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07',
                     send_comment=False) +
      api.gitiles.log('log', 'A', add_change_id=True) + success_step_data +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='zircon',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'https://fuchsia.googlesource.com/zircon'}))

  # Test a successful roll without sending a comment because the change has
  # no Change-Id.
  yield (api.test('zircon_no_changeid') +
      api.properties(project='garnet',
                     manifest='manifest/garnet',
                     import_in='manifest/garnet',
                     import_from='zircon',
                     remote='https://fuchsia.googlesource.com/garnet',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07') +
      api.gitiles.log('log', 'A') + success_step_data +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='zircon',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'https://fuchsia.googlesource.com/zircon'}))

  # Test a successful roll with links to the rolled commits in the commit
  # message.
  yield (api.test('zircon_with_commit_links') +
      api.properties(project='garnet',
                     manifest='manifest/garnet',
                     import_in='manifest/garnet',
                     import_from='zircon',
                     remote='https://fuchsia.googlesource.com/garnet',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07') +
      api.gitiles.log('log', 'A', add_change_id=True) + success_step_data +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='zircon',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'https://fuchsia.googlesource.com/zircon',
                       'gerrithost': 'https://origin-host-review.googlesource.com'}))

  yield (api.test('closing_tree') +
      api.buildbucket.ci_build() +
      api.properties(
          project='garnet',
          manifest='manifest/garnet',
          import_in='manifest/garnet',
          import_from='zircon',
          remote='https://fuchsia.googlesource.com/garnet',
          revision='fc4dc762688d2263b254208f444f5c0a4b91bc07',
          tree_status_host='fuchsia-stem-status.appspot.com',
          tree_status_password='pa$$w0rd',
          monorail_cipd_package='fuchsia/monorail',
          tree_closure_bug_components=['TreeClosure']) +
      api.gitiles.log('log', 'A', add_change_id=True) +
      api.auto_roller.failure_step_data() +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='zircon',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'https://fuchsia.googlesource.com/zircon'}) +
      api.step_data(
          'current tree status',
          stdout=api.json.output({'general_state': 'open', 'key': 12345})))

  yield (api.test('tree_already_closed') +
      api.properties(project='garnet',
                     manifest='manifest/garnet',
                     import_in='manifest/garnet',
                     import_from='zircon',
                     remote='https://fuchsia.googlesource.com/garnet',
                     revision='fc4dc762688d2263b254208f444f5c0a4b91bc07',
                     tree_status_host='fuchsia-stem-status.appspot.com',
                     tree_status_password='pa$$w0rd') +
      api.gitiles.log('log', 'A', add_change_id=True) +
      api.auto_roller.failure_step_data() +
      api.jiri.read_manifest_element(api,
          manifest='manifest/garnet',
          element_name='zircon',
          element_type='import',
          nesting='edit manifest',
          test_output={'remote': 'https://fuchsia.googlesource.com/zircon'}) +
      api.step_data(
          'current tree status',
          stdout=api.json.output({'general_state': 'closed', 'key': 12345})))
