# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import attr

from recipe_engine import recipe_api

UPSTREAM_REF = 'master'

PROJECT_LOG_FORMAT = """\
{project} {old}..{new} ({count} commits)
{commits}
"""

PACKAGE_LOG_FORMAT = """\
{package} {old}..{new}
"""

# The name of the link to the Gerrit change created for a roll. This is
# displayed in the CQ failure error message to help others understand where to
# look when debugging failed rolls.
GERRIT_LINK_NAME = 'gerrit link'


class CQResult(object):
  """Represents the result of waiting for CQ to complete."""

  # CQ completed successfully.
  SUCCESS = 1

  # CQ tryjobs failed.
  FAILURE = 2

  # Timed out waiting for CQ to finish.
  TIMEOUT = 3

  # The CL was manually abandoned.
  ABANDONED = 4

  # The CL bypassed CQ.
  SKIPPED = 5


FAILURE_REASONS = {
    CQResult.FAILURE: 'CQ failed',
    CQResult.TIMEOUT: 'auto-roller timeout',
    CQResult.ABANDONED: 'CL manually abandoned',
}


@attr.s
class GerritChange(object):
  id = attr.ib(type=str)
  project = attr.ib(type=str)
  upstream_ref = attr.ib(type=str)
  host = attr.ib(type=str)
  cq_result = attr.ib(type=CQResult, default=None)

  def __attrs_post_init__(self):
    # pylint: disable=attribute-defined-outside-init
    self._full_id = '~'.join((self.project, self.upstream_ref, self.id))
    self._url = '%s/q/%s' % (self.host, self.id)
    # pylint: enable=attribute-defined-outside-init

  @property
  def full_id(self):
    """Represents the full (unique) change ID for this change and is necessary
    for any Gerrit API calls.
    """
    return self._full_id

  @property
  def url(self):
    """A link to the CL in the Gerrit UI.

    The URL is actually a link to a search query for the change ID. If it's
    the only commit with that change ID (highly likely) then it will open it
    automatically. Unfortunately querying for the full ID doesn't
    automatically open the CL, so we avoid using it.
    """
    return self._url

  @property
  def public_url(self):
    """A URL containing no confidential information for the CL."""
    # For display purposes the full ID is generally too long (41 characters
    # including the I prefix). Gerrit supports lookup by ID prefix, so we can
    # safely truncate the ID as long as it's long enough to still uniquely
    # identify a CL.
    return 'http://go/roll-cl/%s' % self.id[:12]

  @property
  def success(self):
    """Whether the roll was successful.

    A roll is considered successful if CQ passed, or if CQ was bypassed and
    (for a non-dry run) the change was force-submitted.
    """
    return self.cq_result in (CQResult.SUCCESS, CQResult.SKIPPED)

  def raise_if_failed(self):
    """Raise an informative StepFailure if CQ failed."""
    if not self.success:
      # TODO(olivernewman): Display the gerrit link in the build
      # summary_markdown once luci_runner is deployed and Milo is able to
      # display summary_markdown for passed builds.
      msg = 'Failed to roll changes: {reason}.\n\n[{link_name}]({url})'.format(
          reason=FAILURE_REASONS[self.cq_result],
          link_name=GERRIT_LINK_NAME,
          url=self.url,
      )
      raise recipe_api.StepFailure(msg)


class AutoRollerApi(recipe_api.RecipeApi):
  """API for writing auto-roller recipes."""

  CQResult = CQResult

  def __init__(self, poll_interval_secs, poll_timeout_secs, *args, **kwargs):
    # poll_interval_secs and poll_timeout_secs are input properties which come
    # from __init__.PROPERTIES in this directory.
    super(AutoRollerApi, self).__init__(*args, **kwargs)
    self._poll_interval_secs = poll_interval_secs
    self._poll_timeout_secs = poll_timeout_secs

  @property
  def poll_interval_secs(self):
    """Returns how many seconds roll() will wait in between each poll.

    Defined by the input property with the same name.
    """
    return self._poll_interval_secs

  @property
  def poll_timeout_secs(self):
    """Returns how many seconds roll() will poll for.

    Defined by the input property with the same name.
    """
    return self._poll_timeout_secs

  def _repo_has_uncommitted_files(self, repo_dir, check_untracked):
    """Checks whether the git repository at repo_dir has any changes.

    Args:
      repo_dir (Path): Path to the git repository.
      check_untracked (bool): Whether to include untracked files in the check.

    Returns:
      True if there are, and False if not.
    """
    args = ['--modified', '--deleted', '--exclude-standard']
    if check_untracked:
      args.append('--others')
    with self.m.context(cwd=repo_dir):
      step_result = self.m.git(
          'ls-files',
          *args,
          name='check for no-op commit',
          stdout=self.m.raw_io.output(),
          step_test_data=lambda: self.m.raw_io.test_api.stream_output('hello'))
      step_result.presentation.logs['stdout'] = step_result.stdout.split('\n')
    return bool(step_result.stdout.strip())

  def _create_and_push_change(self,
                              gerrit_project,
                              repo_dir,
                              commit_message,
                              commit_untracked,
                              labels,
                              author_override=None,
                              upstream_ref=UPSTREAM_REF):
    """Creates a Gerrit change containing modified files under repo_dir.

    Returns the full (unique) Gerrit change ID for the newly created change.
    """

    with self.m.context(cwd=repo_dir):
      # Generate a change ID from this change based on the diff by first running
      # `git diff` and extracting the output. Then, include information about the
      # committer. Finally, execute `git hash-object` on that output.
      #
      # We generate our own change ID because it allows us to create the Gerrit
      # change via `git push` as opposed to using the API to create a change and
      # then pushing the actual git commit. Creating a change via the API can
      # create a race condition, as Gerrit's backend propagates information
      # asynchronously, and so `git push` may fail. This is generally handled
      # with retries, and so for the gerrit recipe module this is OK since the
      # underlying client can retry, but we cannot easily retry a git push.
      #
      # Note that the Gerrit allows one to generate their own
      # change ID of any form, we simply choose to loosely follow Gerrit's
      # default which is a hash of the commit information (such as the committer's
      # personal information) and the diff itself.
      #
      # Gerrit-generated change IDs are 40-character hex digests prefixed with
      # "I", so we do that here too.

      # Call `git add --all --intend-to-add` to move any new files in the
      # working tree into a 'tracked' state.  `git diff` does not compare
      # 'untracked' files as there is no base in the index.
      if commit_untracked:
        self.m.git('add', '--all', '--intent-to-add')

      # Compute the git diff for the uncommitted changes in the tree.
      diff_step = self.m.git(
          'diff',
          stdout=self.m.raw_io.output(),
          step_test_data=lambda: self.m.raw_io.test_api.stream_output('a diff'))

      # TODO(mknyszek): Include the committer's personal information (such as
      # the service account email for this recipe run) to the value that's
      # hashed in order to reduce the chance that two change IDs conflict. It's OK
      # not to include it now because human-created changes will always have the
      # change ID based on additional info and rollers do not have conflicting diffs
      # (and do not conflict with themselves).

      # Use the hash of the diff and commit information as the change ID so
      # that this CL will collide with any older identical CLs.
      hash_step = self.m.git(
          'hash-object',
          self.m.raw_io.input(diff_step.stdout),
          stdout=self.m.raw_io.output(),
          step_test_data=(
              lambda: self.m.raw_io.test_api.stream_output('abc1' * 10)),
      )

      change_id = 'I%s' % hash_step.stdout.strip()

      # Update message with a Change-Id line and push the roll.
      updated_message = commit_message + ('\nChange-Id: %s\n' % change_id)

      self.m.git.commit(
          message=updated_message,
          author_override=author_override,
          all_tracked=True,
      )

      # Apply labels at push time rather than using `api.gerrit.set_review()`
      # to apply them post-push in order to avoid extra Gerrit API requests as
      # well as a possible race condition when applying labels to a very
      # recently pushed change. See
      # https://gerrit-review.googlesource.com/Documentation/user-upload.html#review_labels.
      push_options = []
      for label, score in labels.items():
        if score != 0:
          # Label push options look like "l=Commit-Queue+2".
          push_options.append('l=%s%+d' % (label, score))

      push_ref = 'HEAD:refs/for/%s' % upstream_ref
      if push_options:
        push_ref += '%' + ','.join(push_options)
      push_step = self.m.git.push(push_ref, ok_ret='any')

      push_failed = (push_step.retcode != 0)
      if push_failed:
        # This is probably a change ID collision - there's already an identical
        # older CL that failed CQ and got abandoned by the roller, so revive it
        # and try CQ again rather than creating a new CL.
        push_step.presentation.step_summary_text = 'rejected by gerrit'
        push_step.presentation.step_text = (
            '\nchange is identical to a previous roll that was abandoned.')
        link_step = self.m.gerrit.restore_change(
            'restore previous roll attempt', change_id)
      else:
        link_step = push_step

      change = GerritChange(
          project=gerrit_project,
          upstream_ref=upstream_ref,
          id=change_id,
          host=self.m.gerrit.host)
      link_step.presentation.links[GERRIT_LINK_NAME] = change.url

      if push_failed:
        # The push command itself sets the Code-Review and Commit-Queue labels,
        # so if the push fails then we'll need to go through the Gerrit API to
        # make sure the labels are still set after the change has been
        # restored.
        self.m.gerrit.set_review('set labels', change_id, labels=labels)

      return change

  def _is_cq_complete(self, iteration, change, dry_run):
    with self.m.context(infra_steps=True):
      details = self.m.gerrit.change_details('check if done (%d)' % iteration,
                                             change.full_id).json.output

    # If the CQ label is un-set, then that means either:
    # * CQ failed (production mode), or
    # * CQ finished (dry-run mode).
    #
    # 'recommended' and 'approved' are objects that appear for a label if
    # somebody gave the label a positive vote (maximum vote (+2) for approved,
    # non-maximum (+1) for 'recommended') and contains the information of one
    # reviewer who gave this vote. There are 4 different states for a label in
    # this sense: 'rejected', 'approved', 'disliked', and 'recommended'. For a
    # given label, only one of these will be shown if the label has any votes
    # in priority order 'rejected' > 'approved' > 'disliked' > 'recommended'.
    # Unfortunately, this is the absolute simplest way to check this. Gerrit
    # provides an 'all' field that contains every vote, but iterating over
    # every vote, or operating under the assumption that there's at least one
    # causes more error cases.
    #
    # Read more at:
    # https://gerrit-review.googlesource.com/Documentation/rest-self.m-changes.html#get-change-detail

    if details['status'] == 'ABANDONED':
      return CQResult.ABANDONED

    # In dry-run mode...
    if dry_run:
      # If CQ drops the CQ+1 label (i.e. 'recommended' state), then that means
      # CQ finished trying. CQ will always remove the CQ+1 label when it's
      # finished, regardless of success or failure.
      if 'recommended' not in details['labels']['Commit-Queue']:
        return CQResult.SUCCESS

    # In production mode...
    else:
      # If it merged, we're done!
      if details['status'] == 'MERGED':
        return CQResult.SUCCESS

      # If CQ drops the CQ+2 label at any point (i.e. 'approved' state), then
      # that always means CQ has failed. CQ will always remove the CQ+2 label
      # when it fails, and it will never remove it on success.
      #
      # Note: Because CQ won't unset the the CQ+2 label when it merges, there's
      # no chance that we might see that the CL hasn't merged with the CQ+2
      # label unset on a successful CQ.
      if 'approved' not in details['labels']['Commit-Queue']:
        return CQResult.FAILURE

    # CQ is still running.
    return None

  def _wait_for_cq(self, change_id, dry_run):
    """Polls gerrit to see if CQ was successful.

    Returns a CQResult representing the status of CQ.
    """
    # Wait 30 seconds before polling for the first time to guard against Gerrit
    # minor replication delays.
    self.m.time.sleep(30)

    with self.m.step.nest('check for completion'):
      # TODO(mknyszek): Figure out a cleaner solution than polling.
      num_iterations = int(self.poll_timeout_secs / self.poll_interval_secs)
      for i in range(num_iterations + 1):
        # Check the status of the CL.
        status = self._is_cq_complete(i, change_id, dry_run)
        if status:
          return status

        # If none of the terminal conditions above were reached (that is, there were
        # no label changes from what we initially set, and the change has not
        # merged or abandoned), then we should wait for |poll_interval_secs| before
        # trying again. Don't sleep after the final check.

        if i < num_iterations:
          self.m.time.sleep(self.poll_interval_secs)

    return CQResult.TIMEOUT

  def attempt_roll(self,
                   gerrit_project,
                   repo_dir,
                   commit_message,
                   commit_untracked=False,
                   force_submit=False,
                   author_override=None,
                   dry_run=False,
                   upstream_ref=UPSTREAM_REF,
                   raise_on_failure=True):
    """Attempts to submit local edits via the CQ.

    It additionally has two modes of operation, dry-run mode and production mode.
    The precise steps it performs are as follows:

     * Create a patch in Gerrit and grab Change ID
     * Create a patch locally with Change ID
     * Push local patch to Gerrit
     * Production mode:
       * Set labels Code-Review+2 and Commit-Queue+2 on Gerrit patch
       * Wait for CQ to finish tryjobs and either merge the change or
         remove the label Commit-Queue+2 (failed tryjobs)
       * Abandon the change if the tryjobs failed
     * Dry-run Mode:
       * Set label Commit-Queue+1 on Gerrit patch
       * Wait for CQ to finish tryjobs and remove label Commit-Queue+1
       * Abandon the change to clean up

    It assumes that repo_dir contains unstaged changes to only tracked files.

    Args:
      gerrit_project (str): The name of the project to roll to in Gerrit, which
        is local to current Gerrit host as defined by api.gerrit.host(). For
        example, "garnet" would be a valid gerrit_project for
        fuchsia-review.googlesource.com.
      repo_dir (Path): The path to the directory containing a local copy of the
        git repo with changes that will be rolled.
      commit_message (str): The commit message for the roll. Note that this method will
        automatically append a Gerrit Change ID to the change. Also, it may be a
        multiline string (embedded newlines are allowed).
      commit_untracked (bool): Whether to commit untracked files as well.
      author_override (dict): Dict representation of a git.Commit_User
        containing name and email keys. If specified, override the author of
        the commit.
      dry_run (bool): Whether to execute this method in dry_run mode.
      upstream_ref (str): The git ref to roll changes onto.
      raise_on_failure (bool): Whether to raise an exception if the roll fails.

    Returns:
      A GerritChange corresponding to the roll CL created, or None if there
      were no changes to roll.
    """
    # Check to see if there are actually any changes in repo_dir before
    # continuing.
    if not self._repo_has_uncommitted_files(repo_dir, commit_untracked):
      self.m.step('no changes to roll', None)
      return None

    labels = {}
    if not dry_run:
      labels['Code-Review'] = 2
    if not force_submit:
      labels['Commit-Queue'] = 1 if dry_run else 2

    # Create the change both locally and remotely and push, applying the
    # specified labels (which will trigger CQ if the Commit-Queue label is
    # set).
    change = self._create_and_push_change(
        gerrit_project=gerrit_project,
        repo_dir=repo_dir,
        commit_message=commit_message,
        commit_untracked=commit_untracked,
        upstream_ref=upstream_ref,
        labels=labels,
        author_override=author_override,
    )

    if force_submit:
      change.cq_result = CQResult.SKIPPED
      if dry_run:
        self._ensure_abandoned(change, reason='would force-submit')
      else:
        self._force_submit(change)
      return change

    change.cq_result = self._wait_for_cq(change, dry_run)

    # Interpret the result and finish.
    if change.success:
      if dry_run:
        # Only abandon the roll on success if it was a dry-run.
        self._ensure_abandoned(change, reason='dry run complete')
    else:
      self._ensure_abandoned(change)

    if raise_on_failure:
      change.raise_if_failed()

    return change

  def _ensure_abandoned(self, change, reason=''):
    if not reason:
      reason = FAILURE_REASONS[change.cq_result]

    if change.cq_result == CQResult.ABANDONED:
      step = self.m.step(reason, None)
    else:
      step = self.m.gerrit.abandon('abandon roll', change.full_id)
      step.presentation.step_text = reason

    step.presentation.links[GERRIT_LINK_NAME] = change.url
    if not change.success:
      step.presentation.status = self.m.step.FAILURE

  def _force_submit(self, change):

    def submit_func():
      step = self.m.gerrit.submit('force-submit change', change.full_id)
      return step.retcode == 0

    # Retry submission in case Gerrit backend replication delays cause 404s.
    self.m.utils.retry(submit_func, max_attempts=5)

  def update_manifest_project(self, manifest, project_name, revision,
                              updated_deps):
    """Updates the revision for a project in a manifest.

    Adds an entry to "updated_deps" if manifest is successfully updated;
    otherwise, no new entries are added.

    Args:
      manifest (Path): Path to the Jiri manifest to update.
      project_name (str): Name of the project in the Jiri manifest to update.
      revision (str): SHA-1 hash representing the updated revision for
        project_name in the manifest.
      updated_deps (OrderedDict): A dictionary mapping project name to a formatted
          log of the corresponding changes.

    Returns:
      The project's remote property.
    """
    remote = self.m.jiri.read_manifest_element(
        manifest=manifest,
        element_type='project',
        element_name=project_name,
    ).get('remote')
    changes = self.m.jiri.edit_manifest(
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
    if not changes['projects']:
      self.m.step.active_result.presentation.step_text = (
          'manifest up-to-date, nothing to roll')
      return remote

    old_rev = changes['projects'][0]['old_revision']
    new_rev = changes['projects'][0]['new_revision']
    log = self.m.gitiles.log(
        remote,
        '%s..%s' % (old_rev, new_rev),
        step_name='log %s' % project_name)
    formatted_log = PROJECT_LOG_FORMAT.format(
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

    # Add dependency update entry
    updated_deps[project_name] = formatted_log
    return remote

  def update_manifest_package(self, manifest, package_name, version,
                              updated_deps):
    """Updates the version for a package in a manifest.

    Adds an entry to "updated_deps" if manifest is successfully updated;
    otherwise, no new entries are added.

    Args:
      manifest (Path): Path to the Jiri manifest to update.
      package_name (str): Name of the package in the Jiri manifest to update.
      version (str): String representing the updated version for package_name
        in the manifest.
      updated_deps (OrderedDict): A dictionary mapping package name to a
        formatted log of the corresponding changes.
    """
    changes = self.m.jiri.edit_manifest(
        manifest=manifest,
        packages=[(package_name, version)],
        test_data={
            'packages': [{
                'old_version': 'git_revision:abc123',
                'new_version': 'git_revision:def456'
            }],
        },
        name='jiri edit %s' % package_name,
    )
    if not changes['packages']:
      self.m.step.active_result.presentation.step_text = (
          'manifest up-to-date, nothing to roll')
      return

    formatted_log = PACKAGE_LOG_FORMAT.format(
        package=package_name,
        old=changes['packages'][0]['old_version'],
        new=changes['packages'][0]['new_version'],
    )

    # Add dependency update entry
    updated_deps[package_name] = formatted_log
