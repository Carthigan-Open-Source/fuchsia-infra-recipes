# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Launch and retry swarming jobs until they pass or we hit max attempts."""

import itertools

import attr
from recipe_engine import recipe_api

DEFAULT_MAX_ATTEMPTS = 2
DEFAULT_COLLECT_TIMEOUT = '5m'


@attr.s
class Attempt(object):
  """References a specific attempt of a task."""

  index = attr.ib(type=int)  # Number of prior attempts.
  task_id = attr.ib(type=str)
  host = attr.ib(type=str, default=None)
  task_ui_link = attr.ib(type=str, default=None)
  # api.swarming.TaskResult from api.swarming.collect() call.
  result = attr.ib(default=None)

  def __attrs_post_init__(self):
    # The led module gives the host and the id, but the swarming module
    # gives the link and the id. Require the id (since it has no default
    # above) and require either the host or task_ui_link attributes.
    assert self.host or self.task_ui_link
    if not self.task_ui_link:
      self.task_ui_link = 'https://%s/task?id=%s' % (self.host, self.task_id)

  @property
  def name(self):
    return 'attempt %d' % self.index

  @property
  def in_progress(self):
    return self.result is None

  # TODO(mohrr) add hook for pass/fail beyond swarming task level.
  # In some cases may need to examine isolated output to determine pass/fail.
  @property
  def success(self):
    if not self.result:
      return False

    try:
      self.result.analyze()
      return True
    except recipe_api.StepFailure:
      return False


class Task(object):
  """Metadata about tasks, meant to be subclassed.

  Subclasses must define a launch() method. It must launch a task (using
  swarming, led, or something else), create an Attempt object, and append
  it to self.attempts. The attempt object requires task_id and host from
  the swarming or led result and an index equal to the prior length of
  self.results.
  """

  def __init__(self, api, name):
    self._api = api
    self.name = name
    self.attempts = []

  @property
  def success(self):
    return self.attempts and self.attempts[-1].success

  @property
  def in_progress(self):
    return self.attempts and self.attempts[-1].in_progress

  def launch(self):
    assert False, 'Subclasses must define launch() method.'  # pragma: no cover

  @property
  def result(self):
    assert self.attempts
    return self.attempts[-1].result


class RetrySwarmingApi(recipe_api.RecipeApi):
  """Launch and retry swarming jobs until they pass or we hit max attempts."""

  Task = Task
  Attempt = Attempt

  def __init__(self, *args, **kwargs):
    super(RetrySwarmingApi, self).__init__(*args, **kwargs)
    self._tasks_by_id = {}

  def _is_complete(self, result):
    # At the moment results have a bunch of fields set to None if incomplete.
    # On the assumption this will be changed at some point I'm also checking
    # the state explicitly.
    if result.name is None:
      return False

    return result.state not in {
        self.m.swarming.TaskState.RUNNING,
        self.m.swarming.TaskState.PENDING,
    }

  def _launch_and_collect(self,
                          tasks,
                          max_attempts,
                          collect_timeout,
                          collect_output_dir):
    """Launch necessary tasks and process those that complete.

    Launch any tasks that are not currently running, have not passed,
    and have not exceeded max_attempts.

    After launching tasks, wait for all tasks to complete (those just
    launched as well as those that have been running for awhile), but
    timeout after collect_timeout.  Summarize the jobs that have just
    passed or failed as well as those still running (with swarming
    links).

    This function is mostly stateless. The caller must pass in the
    same arguments for each invocation, and state is kept inside the
    tasks themselves.

    Args:
      tasks (list[Task]): tasks to execute
      max_attempts (int): maximum number of attempts per task
      collect_timeout (str): duration to wait for tasks to complete
        (format: https://golang.org/pkg/time/#ParseDuration)
      collect_output_dir (Path|None): output directory to pass to
        api.swarming.collect()

    Returns:
      Number of jobs still running or to be relaunched. As long as this
      is positive the caller should continue calling this method.
    """

    summary = []
    # Launch tasks.
    with self.m.step.nest('launch'):
      num_launches = 0
      for task in tasks:
        if task.in_progress or task.success:
          continue

        if len(task.attempts) >= max_attempts:
          continue

        with self.m.step.nest(task.name) as task_step:
          attempt = task.launch()
          self._tasks_by_id[attempt.task_id] = task
          num_launches += 1

          task_step.presentation.links['Swarming task'] = attempt.task_ui_link

      if num_launches:
        summary.append('%d launched' % num_launches)

    results = []
    task_ids = [x.attempts[-1].task_id for x in tasks if x.in_progress]
    if task_ids:
      results = self.m.swarming.collect(
          'collect',
          task_ids,
          timeout=collect_timeout,
          output_dir=collect_output_dir,
      )

    # Sometimes collect doesn't respond with all the requested task ids.
    # We ignore those tasks for this step, but make sure to run this method
    # again, hoping collect will give us data on them the next time around.
    # (This also makes testing this module much easier.)
    num_missed_by_collect = len(task_ids) - len(results)

    completed = [result for result in results if self._is_complete(result)]
    incomplete = [
        result for result in results if not self._is_complete(result)
    ]
    # TODO(fxb/35021) Need a more flexible way of determining pass/fail.
    failed = [result for result in completed if not result.success]
    passed = [result for result in completed if result.success]

    def present_task_list(list_name, task_list):
      """Create a step with swarming links to each task."""
      if task_list:
        with self.m.step.nest('%s tasks' % list_name) as list_step:
          for result in task_list:
            task = self._tasks_by_id[result.id]
            attempt = task.attempts[-1]
            name = '%s (%s)' % (task.name, attempt.name)
            list_step.presentation.links[name] = attempt.task_ui_link
            if self._is_complete(result):
              attempt.result = result
        summary.append('%d %s' % (len(task_list), list_name))

    present_task_list('passed', passed)
    present_task_list('failed', failed)
    present_task_list('incomplete', incomplete)

    to_be_relaunched = [
        x for x in tasks if not x.success and len(x.attempts) < max_attempts
    ]

    failed_after_max_attempts = [
        x for x in tasks
        if (not x.success and
            not x.in_progress and
            len(x.attempts) >= max_attempts)
    ]
    if failed_after_max_attempts:
      summary.append('%d failed after max attempts' %
                     len(failed_after_max_attempts))

    self.m.step.active_result.presentation.step_summary_text = ', '.join(
        summary)

    return len(to_be_relaunched) + len(incomplete) + num_missed_by_collect

  def run_tasks(self,
                tasks,
                max_attempts=DEFAULT_MAX_ATTEMPTS,
                collect_timeout=DEFAULT_COLLECT_TIMEOUT,
                collect_output_dir=None):
    """Launch all tasks, retry until max_attempts reached, return results.

    Args:
      tasks (seq[Task]): tasks to execute
      max_attempts (int): maximum number of attempts per task
      collect_timeout (str): duration to wait for tasks to complete
        (format: https://golang.org/pkg/time/#ParseDuration)
      collect_output_dir (Path|None): output directory to pass to
        api.swarming.collect()

    Returns:
      Number of tasks that did not pass.
    """

    with self.m.step.nest('launch/collect'), self.m.context(infra_steps=True):
      for i in itertools.count(0):
        with self.m.step.nest(str(i)):
          if not self._launch_and_collect(
              tasks=tasks,
              max_attempts=max_attempts,
              collect_timeout=collect_timeout,
              collect_output_dir=collect_output_dir):
            break

    failed = [x for x in tasks if not x.success]
    return len(failed)

  def _add_result_step(self, task):
    """Create a new step with the swarming links."""
    step = self.m.step(task.name, None)
    for attempt in task.attempts:
      name = '%s (%s)' % (attempt.name, 'pass' if attempt.success else 'fail')
      step.presentation.links[name] = attempt.task_ui_link
    if task.success:
      step.presentation.status = self.m.step.SUCCESS
    else:
      step.presentation.status = self.m.step.FAILURE

  def present_tasks(self, tasks):
    """Present results as steps.

    Examine tasks for pass/fail status and create step data for displaying
    that status. Group all passes under one step and all failures under
    another step. Passes that failed at least once are also listed as
    flakes.

    Args:
      tasks (seq[Task]): tasks to examine
    """

    # TODO(mohrr) add hooks to include task-specific data beyond pass/fail.
    passed = [x for x in tasks if x.success]
    failed = [x for x in tasks if not x.success]

    flaked = []
    with self.m.step.nest('passes') as step:
      for task in passed:
        self._add_result_step(task)
        if len(task.attempts) > 1:
          flaked.append(task)
      step.presentation.step_summary_text = '%d passed' % len(passed)

    with self.m.step.nest('flakes') as step:
      for task in flaked:
        self._add_result_step(task)
      step.presentation.step_summary_text = '%d flaked' % len(flaked)

    with self.m.step.nest('failures') as step:
      for task in failed:
        self._add_result_step(task)
      step.presentation.step_summary_text = '%d failed' % len(failed)

    if not failed:
      self.m.step('all tasks passed', None)  # pragma: no cover

  def raise_failures(self, tasks):
    """Raise an exception if any tasks failed.

    Examine tasks for pass/fail status. If any failed, raise a StepFailure.

    Args:
      tasks (seq[Task]): tasks to examine
    """
    failed = [x for x in tasks if not x.success]
    if failed:
      raise self.m.step.StepFailure('task(s) failed: %s' %
                                    ', '.join(x.name for x in failed))
