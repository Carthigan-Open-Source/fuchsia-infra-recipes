# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import attr
import re

from recipe_engine import recipe_api
from recipe_engine.config_types import Path

from RECIPE_MODULES.fuchsia.swarming_retry import api as swarming_retry_api
from RECIPE_MODULES.fuchsia.testing_requests import api as testing_requests_api
from RECIPE_MODULES.fuchsia.utils import nice_duration, pluralize

# List of available targets.
TARGETS = ['x64', 'arm64']

# Name of BigQuery project and table for uploading artifacts.
BIGQUERY_PROJECT = 'fuchsia-infra'
BIGQUERY_ARTIFACTS_DATASET = 'artifacts'
TEST_SUMMARY_JSON = 'summary.json'
# What to name the file that contains the swarming task output.
TEST_TASK_OUTPUT_FILE = 'infra_and_test_std_and_klog.txt'
COVARGS_LOG_LEVEL = 'debug'
COVARGS_OUTPUT_JSON = 'covargs-output.json'
CODE_COVERAGE_BUCKET = 'code-coverage-data'
CODE_COVERAGE_PATH = '{type}/{host}/{project}/{change}/{bucket}/{builder}/{id}/metadata'
COVERAGE_REPORT_NAME = 'index.html'

SPECIAL_FAILURE_LOG_STRINGS = ('ZIRCON KERNEL PANIC', 'ZIRCON KERNEL OOPS',
                               'DEVICE SUSPEND TIMED OUT', 'ASSERT FAILED')
SPECIAL_FAILURE_LOG_STRINGS_POSSIBLY_FOUND_IN_TESTS = (
    'DEVICE SUSPEND TIMED OUT', 'ASSERT FAILED')
SPECIAL_FAILURE_LOG_PATTERNS = (re.compile(r'ERROR: [A-Za-z]+Sanitizer'),)
# These files may contain the output of tests, and thus
# SPECIAL_FAILURE_LOG_STRINGS_POSSIBLY_FOUND_IN_TESTS applies.
LOG_FILES_WITH_TEST_OUTPUT = (TEST_TASK_OUTPUT_FILE,
                              testing_requests_api.SERIAL_LOG_NAME)
# Flag names from
# https://fuchsia.googlesource.com/fuchsia/+/master/tools/testing/tefmocheck/cmd/main.go
LOG_NAME_TO_TEFMOCHECK_FLAG = {
    TEST_TASK_OUTPUT_FILE: '-swarming-output',
    testing_requests_api.SERIAL_LOG_NAME: '-serial-log',
    testing_requests_api.SYSLOG_NAME: '-syslog',
}


@attr.s
class FuchsiaTestResults(object):
  """Represents the result of testing of a Fuchsia build.

  Attributes:
    from_fuchsia (bool): Whether the tests ran on Fuchsia.
    results_dir (Path): The directory that the test results have been copied
      into.
    output_dir (Path): A directory containing the outputs of the swarming
      task that ran these tests. Anything that's in this directory will be
      uploaded to GCS when upload_results() is called.
    swarming_task_id (str): The ID of the task that ran these tests.
    symbolizer_json_output (Path or None): The path to the json trigger
      information produced by the symbolizer.
    env_name (str): The name of the task that ran these tests.
    legacy_qemu (bool): Whether these tests were run using QEMU with
      runtests (no ssh).
    api (RecipeApi): The api to use for accessing recipe modules from this
      object.
    summary_bytes (bytes): The contents of TEST_SUMMARY_JSON.
  """

  from_fuchsia = attr.ib(type=bool)
  results_dir = attr.ib(type=Path)
  output_dir = attr.ib(type=Path)
  swarming_task_id = attr.ib(type=str)
  symbolizer_json_output = attr.ib(type=Path)
  _env_name = attr.ib(type=str)
  _legacy_qemu = attr.ib(type=bool)
  _api = attr.ib(type=recipe_api.RecipeApi)
  _summary_bytes = attr.ib(type=bytes)

  # A mapping of relative paths to files in the results_dir containing
  # stdout+stderr data to strings containing those contents.
  _outputs = attr.ib(factory=dict, init=False)

  # Set lazily by the `summary` property, not a parameter to __init__.
  _summary = attr.ib(None, init=False)

  # Constants representing the result of running a test. These enumerate the
  # values of the 'results' field of the entries in the summary.json file
  # obtained from the target device.
  _TEST_RESULT_PASS = 'PASS'
  _TEST_RESULT_FAIL = 'FAIL'

  @property
  def summary(self):
    """The parsed summary file as a Dict or {} if missing."""
    if self._summary is None:
      self._summary = self._parse_summary()
    return self._summary

  @property
  def passed_tests(self):
    """All entries in |self._outputs| for tests that passed."""
    return self._filter_tests_by_result(self._TEST_RESULT_PASS)

  @property
  def failed_tests(self):
    """All entries in |self._outputs| for tests that failed."""
    return self._filter_tests_by_result(self._TEST_RESULT_FAIL)

  def _filter_tests_by_result(self, result):
    """Returns all entries in |self._outputs| whose result is |result|.

    Args:
      result (String): one of the _TEST_RESULT_* constants from this class.

    Returns:
      A dict whose keys are the test names and whose values are the paths to
      the files containing each test's stderr+stdout data.
    """
    return [
        # tests may be present but set to None.
        test
        for test in (self.summary.get('tests') or ())
        if test['result'] == result
    ]

  def _parse_summary(self):
    if not self._summary_bytes:
      return {}

    try:
      return self._api.json.loads(self._summary_bytes)
    except ValueError as e:  # pragma: no cover
      # TODO(olivernewman): JSONDecodeError in python >=3.5
      raise self._api.step.StepFailure('Invalid %s: %s' %
                                       (TEST_SUMMARY_JSON, e.args[0]))

  def present_tests(self, show_failures_in_red, show_passed):
    for test in self.failed_tests:
      name = 'failed: %s' % test['name']
      stdio_file = test['output_file']
      if stdio_file not in self._outputs:
        self._outputs[stdio_file] = self._api.file.read_text(
            name, self.results_dir.join(stdio_file), test_data='output')
        step = self._api.step.active_result
        # file.read_text creates a step that displays a log of the file contents
        # with the name as the basename of the file read. We want to remove this
        # log and rename it to `stdio`.
        step.presentation.logs.pop(self._api.path.basename(stdio_file))
      else:
        step = self._api.step(name, None)
      step.presentation.logs['stdio'] = self._outputs[stdio_file].splitlines()
      if show_failures_in_red:
        step.presentation.status = self._api.step.FAILURE

    # There's recipe overhead that makes step creation slow, which we mitigate
    # by cramming all the passed tests into a single step. We also skip
    # presenting stdio since it's generally only useful if the test failed.
    with self._api.step.nest('all passed tests') as passed_tests_step:
      passed_tests_step.presentation.step_summary_text = pluralize(
          'passed test', self.passed_tests)
      if show_passed:
        # Start with a newline to prevent the first test from showing up on
        # the same line as the step name.
        passed_tests_step.presentation.step_text = ''.join(
            '\n' + test['name'] for test in self.passed_tests)

  def get_output(self, output_path):
    """Returns the contents of the file at output_path.

    The output_path should be a relative path to the results_dir.
    """
    if output_path not in self._outputs:
      self._outputs[output_path] = self._api.file.read_text(
          'read %s' % output_path,
          self.results_dir.join(output_path),
          test_data='output')
    return self._outputs[output_path]

  def upload_results(self, gcs_bucket, upload_to_catapult):
    """Upload select test results (e.g., coverage data) to a given GCS bucket."""
    assert gcs_bucket
    with self._api.step.nest('upload %s test results' % self._env_name):
      if self.summary:
        # Save the summary JSON to the test shard output dir so it gets
        # uploaded to GCS for easy access by e.g. Dachsiaboard.
        summary_path = self.output_dir.join(TEST_SUMMARY_JSON)
        assert not self._api.path.exists(summary_path), (
            'test output files should not be named %s' % TEST_SUMMARY_JSON)
        self._api.file.write_json('write %s' % TEST_SUMMARY_JSON, summary_path,
                                  self.summary)

      self._upload_outputs(gcs_bucket)

      if upload_to_catapult:
        self._api.upload.test_outputs_to_catapult(self.output_dir)

  def _upload_outputs(self, gcs_bucket):
    self._api.upload.directory_to_gcs(
        source=self.output_dir,
        bucket=gcs_bucket,
        # Namespace to avoid collision across shards and attempts.
        subpath='%s/%s' % (self._env_name, self.swarming_task_id),
    )

  def raise_failures(self):
    """Raises a step failure if there were test failures."""
    if not self.summary:
      # Halt with step failure if summary file is missing.
      raise self._api.step.StepFailure(
          'Test summary JSON not found, see %s for details' %
          TEST_TASK_OUTPUT_FILE)

    failed_tests = [t['name'] for t in self.failed_tests]
    if failed_tests:
      # Halt with a step failure.
      raise self._api.step.StepFailure('%s failed: %s' % (
          pluralize('test', failed_tests),
          ', '.join(failed_tests),
      ))


class Task(swarming_retry_api.TriggeredTask):
  """Task processes and presents results of testing Swarming tasks."""

  def __init__(self,
               request,
               api,
               symbolize_tool,
               llvm_symbolizer,
               debug_symbol_url,
               tefmocheck,
               minfs=None,
               legacy_qemu=False,
               **kwargs):
    super(Task, self).__init__(request, api, **kwargs)
    self._symbolize_tool = symbolize_tool
    self._llvm_symbolizer = llvm_symbolizer
    self._debug_symbol_url = debug_symbol_url
    self._tefmocheck = tefmocheck
    self._minfs = minfs
    self._legacy_qemu = legacy_qemu
    # Test shards with the 'multiplied:' prefix come from
    # tools/integration/testsharder/shard.go in fuchsia.git. They were
    # specifically created to run a test or set of tests many times to look
    # for flakes. It doesn't make sense to retry these when they fail--the
    # goal is to see if they fail not to get them to pass.
    if self.name.startswith('multiplied:'):
      self.max_attempts = 1

  def process_result(self):
    """Processes the results produced by a test shard."""
    attempt = self.attempts[-1]
    assert attempt.result
    result = attempt.result

    if result.isolated_outputs:
      attempt.task_outputs_link = result.isolated_outputs.url

    @attr.s
    class _LogToProcess(object):
      name = attr.ib(type=str)
      data = attr.ib(type=str)
      path = attr.ib(type=Path)
      symbolizer_json_output = attr.ib(type=Path, default=None)

    swarming_summary_path = self._api.path.mkstemp()
    self._api.file.write_raw('write swarming summary JSON',
                             swarming_summary_path,
                             self._api.json.dumps(result.raw))

    tefmocheck_cmd = [
        self._tefmocheck, '-swarming-summary-json', swarming_summary_path
    ]

    # Used by process_coverage in fuchsia.py.
    # TODO(fxbug.dev/9847): Remove once that code is removed.
    attempt.symbolizer_json_output = self._api.path['cleanup'].join(
        '%s-%d-%s' %
        (self.name, attempt.index, self._api.symbolize.OUTPUT_JSON))
    to_process = [
        _LogToProcess(
            name=TEST_TASK_OUTPUT_FILE,
            path=result.output_dir.join(TEST_TASK_OUTPUT_FILE),
            data=result.output,
            symbolizer_json_output=attempt.symbolizer_json_output)
    ]
    for log_name in (testing_requests_api.SYSLOG_NAME,
                     testing_requests_api.SERIAL_LOG_NAME):
      if log_name in result.outputs:
        to_process.append(
            _LogToProcess(
                name=log_name,
                path=result.outputs[log_name],
                data=self._api.file.read_text(
                    'read %s' % log_name,
                    result.outputs[log_name],
                    test_data='extra log contents')))

    for log in to_process:
      tefmocheck_flag_name = LOG_NAME_TO_TEFMOCHECK_FLAG.get(log.name)
      if tefmocheck_flag_name:
        tefmocheck_cmd.extend((tefmocheck_flag_name, log.path))
      # Symbolize and overwrite so that tefmocheck and logdog see the
      # symbolized versions.
      if self._api.testing.task_targets_fuchsia(result):
        # Non-Fuchsia should already be symbolized, and attempting to use
        # the symbolizer may fail, if e.g. it was built on Mac and this is
        # running on Linux.
        attempt.logs[log.name] = self._api.symbolize(
            symbolize_tool=self._symbolize_tool,
            llvm_symbolizer=self._llvm_symbolizer,
            data=log.data,
            name='symbolize %s' % log.name,
            debug_symbol_url=self._debug_symbol_url,
            symbolizer_output=log.path,
            json_output=log.symbolizer_json_output,
        )
      else:
        attempt.logs[log.name] = log.data
        if not self._api.path.exists(log.path):
          # Ensure it exists on file system even if we didn't symbolize
          # so that it gets uploaded to GCS later.
          self._api.file.write_raw(
              'write %s' % log.name, log.path, log.data, include_log=False)
      self._api.path.mock_add_paths(log.path)
      with self._api.step.nest('check log %s' % log.name) as presentation:
        special_failure = self._api.testing.match_special_failure(
            attempt.logs[log.name],
            test_output=(log.name in LOG_FILES_WITH_TEST_OUTPUT))
        if special_failure:
          presentation.status = self._api.step.FAILURE
          presentation.step_summary_text = 'found "%s"' % special_failure
          attempt.failure_reason = ('found "%s" in %s' %
                                    (special_failure, log.name))

    if not attempt.failure_reason and not result.success:
      # If the task is in an unknown state or completed, but the executed command returned
      # a non-zero exit code, this points to a tooling failure.
      # TODO(fxbug.dev/51545): Move this check into tefmocheck.
      if result.state is None or result.state == self._api.swarming.TaskState.COMPLETED:
        attempt.failure_reason = 'tooling failure'
      else:
        attempt.failure_reason = (result.state.name).replace('_', ' ').lower()

    attempt.test_results = None
    test_results_dir = self._api.testing.results_dir_on_host.join(result.id)
    summary_json_path = test_results_dir.join(TEST_SUMMARY_JSON)
    # If the swarming task failed, extracting test results will likely fail.
    if result.success:
      self._api.testing.extract_test_results(
          step_name='extract results',
          task_result=result,
          directory=test_results_dir,
          minfs_path=self._minfs)

    summary_bytes = None
    if self._api.path.exists(summary_json_path):
      tefmocheck_cmd.extend(('-test-summary-json', summary_json_path))
      # TODO(fxbug.dev/52175): remove reading summaryhere once we can always call
      # tefmocheck
      summary_bytes = self._api.file.read_raw('read %s' % TEST_SUMMARY_JSON,
                                              summary_json_path)
      attempt.logs[TEST_SUMMARY_JSON] = summary_bytes

    # We can't call tefmocheck if the build happened on a mac because
    # this recipe runs on Linux and the build system can't cross-compile.
    # TODO(fxbug.dev/52175): Fix and get rid of this logic.
    file_output = self._api.step(
        'file tefmocheck',
        [
            'file',
            # fail on errors
            '-E',
            # omit file name in output
            '--brief',
            self._tefmocheck
        ],
        stdout=self._api.raw_io.output(),
        step_test_data=lambda: self._api.raw_io.test_api.stream_output(
            'ELF 64-bit LSB executable')).stdout
    can_run_tefmocheck = file_output.startswith('ELF')
    if can_run_tefmocheck:
      summary_bytes = self._api.step(
          'tefmocheck', tefmocheck_cmd, stdout=self._api.raw_io.output()).stdout
      attempt.logs[TEST_SUMMARY_JSON] = summary_bytes

    test_results = FuchsiaTestResults(
        from_fuchsia=self._api.testing.task_targets_fuchsia(result),
        results_dir=test_results_dir,
        swarming_task_id=result.id,
        symbolizer_json_output=attempt.symbolizer_json_output,
        env_name=result.name,
        legacy_qemu=self._legacy_qemu,
        api=self._api,
        output_dir=result.output_dir,
        summary_bytes=summary_bytes)
    attempt.test_results = test_results
    failed_tests = test_results.failed_tests
    if failed_tests:
      attempt.failure_reason = '%s failed' % pluralize('test', failed_tests)
    # Log the contents of each output file mentioned in the summary.
    # Note this assumes the outputs are all valid UTF-8 (See fxb/9500).
    for output_name, output_path in test_results.summary.get('outputs',
                                                             {}).iteritems():
      attempt.logs[output_name] = test_results.get_output(output_path)

  def present_attempt(self, _, attempt, category=None):
    """Present an Attempt when summarizing results at the end of the run.

    Args:
      attempt (Attempt): the Attempt to present
      category (str): the group of tasks ('passes', 'failures', or
        'flakes') that this attempt should be presented under
    """
    show_failures_in_red = True
    # The 'passes' category includes all attempts of all tasks that
    # eventually passed, so it includes some failures. Show those in
    # green so people don't get confused and think the overall task
    # failed.
    # TODO(fxb/36647) after this bug is fixed show these steps in
    # red, but show parent steps of those in green.
    if category == 'passes':
      show_failures_in_red = False

    name = '%s (%s)' % (attempt.name, 'pass' if attempt.success else 'fail')
    with self._api.step.nest(name) as presentation:
      if show_failures_in_red and not attempt.success:
        presentation.status = self._api.step.FAILURE
      self._present(
          presentation,
          attempt,
          show_failures_in_red=show_failures_in_red,
          show_passed=True,
      )

  def present_status(self, parent_step, attempt, **kwargs):
    """Present an Attempt while showing progress in launch/collect step.

    Args:
      parent_step (Step): will always be 'passed tasks' or 'failed tasks'
      attempt (Attempt): the Attempt to present
    """
    del kwargs, parent_step  # Unused.
    with self._api.step.nest('%s (%s)' %
                             (self.name, attempt.name)) as presentation:
      self._present(
          presentation, attempt, show_failures_in_red=False, show_passed=False)

  def _present(self, presentation, attempt, show_failures_in_red, show_passed):
    """Present an Attempt.

    Choosing to do largely the same thing for both kinds of presentations.

    Args:
      presentation (StepPresentation): where to present the attempt info
      attempt (api.swarming_retry.Attempt): object to present
      show_failures_in_red (bool): show failures in red (for final
          'flakes' and 'failures' steps) or not (for 'launch/collect'
          progress and 'passes' steps)
      show_passed (bool): show the names of passed tests (only done for
          the end)

    Note: the 'passes' step can have failures underneath it because the
    first attempt can fail but the retry passed.
    """
    if attempt.result.duration_secs:
      presentation.step_text = nice_duration(attempt.result.duration_secs)

    presentation.presentation.links['swarming task'] = attempt.task_ui_link
    if attempt.task_outputs_link:
      presentation.links['task outputs'] = attempt.task_outputs_link

    if attempt.failure_reason:
      presentation.step_summary_text = attempt.failure_reason

    for log, data in attempt.logs.iteritems():
      presentation.logs[log] = data

    if attempt.test_results:
      test_results = attempt.test_results

      # Log the contents of each output file mentioned in the summary.
      # Note this assumes the outputs are all valid UTF-8 (See fxb/9500).
      for name, path in test_results.summary.get('outputs', {}).iteritems():
        presentation.logs[name] = test_results.get_output(path).split('\n')

      test_results.present_tests(
          show_failures_in_red=show_failures_in_red, show_passed=show_passed)


class _ShardedTestRunner(object):
  """Handles running and analyzing tests that have been split into shards."""

  def __init__(self, api, debug_symbol_url, llvm_symbolizer, max_attempts,
               rerun_budget_secs, swarming_output_dir, symbolize_tool,
               task_requests, tefmocheck):
    self._api = api
    self._max_attempts = max_attempts
    launch_deadline_time = None
    self._present = True
    if rerun_budget_secs:
      # If we have a rerun deadline, we want to run the tests as many times as
      # possible within that time regardless of whether the tasks pass or fail,
      # so we don't care about setting a max number of attempts.
      self._max_attempts = float('inf')
      # Presenting results is currently slow due to inefficiencies in
      # the recipe engine. For builds that have rerun_budget_secs enabled,
      # we only care about consuming the data after it's been uploaded, not
      # from the Milo build page, so skip presentation.
      self._present = False
      launch_deadline_time = self._api.time.time() + rerun_budget_secs
    self._swarming_output_dir = swarming_output_dir

    self.tasks = []
    for task_request in task_requests:
      if rerun_budget_secs:
        # Rerun tasks should not block other tasks.
        task_request = task_request.with_priority(task_request.priority + 1)
      self.tasks.append(
          Task(
              request=task_request,
              api=self._api,
              symbolize_tool=symbolize_tool,
              llvm_symbolizer=llvm_symbolizer,
              debug_symbol_url=debug_symbol_url,
              tefmocheck=tefmocheck,
              launch_deadline_time=launch_deadline_time,
          ))

  def run_tests(self):
    """Runs all test shards and returns a Task object for each."""
    # TODO(fxb/35021) use context manager.
    self._api.swarming_retry.run_tasks(
        tasks=self.tasks,
        collect_output_dir=self._swarming_output_dir,
        max_attempts=self._max_attempts,
        present=self._present,
    )

    if self._present:
      self._api.swarming_retry.present_tasks(tasks=self.tasks)

    return self.tasks


class FuchsiaTestApi(recipe_api.RecipeApi):
  """API for running tests and processing test results."""

  FuchsiaTestResults = FuchsiaTestResults

  TEST_SUMMARY_JSON = TEST_SUMMARY_JSON

  def __init__(self, *args, **kwargs):
    super(FuchsiaTestApi, self).__init__(*args, **kwargs)
    self._swarming_retry_tasks = None

  def process_coverage(self, covargs_path, summary_files,
                       symbolizer_output_files, debug_symbol_url, llvm_profdata,
                       llvm_cov, gcs_bucket):
    # TODO(fxb/49473): Move this function to the coverage recipe once it is no
    # longer being called by the fuchsia recipe.
    output_dir = self.m.path['cleanup'].join('coverage')
    report_dir = self.m.path['cleanup'].join('metadata')
    temp_dir = self.m.path.mkdtemp('covargs')

    cmd = [
        covargs_path,
        '-level',
        COVARGS_LOG_LEVEL,
        '-json-output',
        self.m.json.output(
            name=COVARGS_OUTPUT_JSON,
            leak_to=temp_dir.join(COVARGS_OUTPUT_JSON)),
        '-output-dir',
        output_dir,
        '-llvm-profdata',
        llvm_profdata,
        '-llvm-cov',
        llvm_cov,
        '-symbol-server',
        debug_symbol_url,
        '-symbol-cache',
        self.m.path['cache'].join('symbol'),
        # TODO: remove this flag when debugging phase is over.
        '-save-temps',
        temp_dir,
        '-report-dir',
        report_dir,
        # TODO: is there a way to recover this path?
        '-base',
        '/b/s/w/ir/k/fuchsia',
    ]

    for summary_file in summary_files:
      cmd.extend(['-summary', summary_file])
    for output_file in symbolizer_output_files:
      cmd.extend(['-symbolize-dump', output_file])

    try:
      self.m.step('covargs', cmd)
    finally:
      # TODO: remove this flag when debugging phase is over.
      result = self.m.step.active_result
      isolated = self.m.isolated.isolated(temp_dir)
      isolated.add_dir(temp_dir)
      isolated_hash = isolated.archive('isolate')
      result.presentation.properties['isolated'] = isolated_hash

    # TODO: move this into gsutil module/deduplicate this with other GCS logic
    dst = 'builds/%s/coverage' % self.m.buildbucket_util.id
    try:
      self.m.gsutil.rsync(
          name='upload coverage',
          src=output_dir,
          bucket=gcs_bucket,
          dst=dst,
          recursive=True,
          gzip_exts=['html'],
          options={
              'parallel_process_count': self.m.platform.cpu_count,
              'parallel_thread_count': 1,
          },
          multithreaded=True)
    finally:
      coverage_report_step = self.m.step('coverage report', None)
      link = self.m.gsutil._http_url(
          gcs_bucket, self.m.gsutil.join(dst, COVERAGE_REPORT_NAME), True)
      coverage_report_step.presentation.links[COVERAGE_REPORT_NAME] = link

    gitiles_commit = self.m.buildbucket.build.input.gitiles_commit
    if gitiles_commit.host and gitiles_commit.project and gitiles_commit.id:
      dst = CODE_COVERAGE_PATH.format(
          type='postsubmit',
          host=gitiles_commit.host,
          project=gitiles_commit.project,
          change=gitiles_commit.id,
          bucket=self.m.buildbucket.build.builder.bucket,
          builder=self.m.buildbucket.build.builder.builder,
          id=self.m.buildbucket.build.id,
      )
      step_result = self.m.gsutil.rsync(
          name='upload report',
          src=report_dir,
          bucket=CODE_COVERAGE_BUCKET,
          dst=dst,
          recursive=True,
          options={
              'parallel_process_count': self.m.platform.cpu_count,
              'parallel_thread_count': 1,
          },
          multithreaded=True)
      step_result.presentation.properties.update({
          'coverage_metadata_gs_path': dst,
          'coverage_gs_bucket': CODE_COVERAGE_BUCKET,
          'coverage_is_presubmit': False,
      })

  def task_targets_fuchsia(self, task_result):
    # Sharded tasks will have the OS environment in the task name.
    # Deprecated tasks do not have the OS in the name, but they always target
    # fuchsia, so this function should always return true.
    name = task_result.name.lower()
    return 'linux' not in name and 'mac' not in name

  @property
  def results_dir_on_host(self):
    """The directory on host to which host and target test results will be written.

    Target test results will be copied over to this location and host test
    results will be written here. Host and target tests on should write to
    separate subdirectories so as not to collide.
    """
    return self.m.path['cleanup'].join('test_results')

  def extract_test_results(self,
                           step_name,
                           task_result,
                           directory=None,
                           minfs_path=None):
    """Extracts test results from task_result.

    Args:
      step_name (str): The name of the step.
      task_result (api.swarming.TaskResult): The task result from which to extract
        the test results.
      directory (Path): The directory to extract the test results into.
      minfs_path (Path): The path to the minfs tool.
    """
    if self.m.testing_requests.TEST_RESULTS_MINFS_NAME in task_result.outputs:
      assert minfs_path, 'minfs path not set'
      self.m.minfs.minfs_path = minfs_path
      test_results_path = task_result.outputs[
          self.m.testing_requests.TEST_RESULTS_MINFS_NAME]
      self.m.file.ensure_directory('create test results dir', directory)
      self.m.minfs.copy_image(
          step_name=step_name,
          image_path=test_results_path,
          out_dir=directory,
      )
      # Delete the archive so it doesn't get uploaded with the other files in
      # the swarming task's output directory.
      self.m.file.remove('remove %s' % self.m.path.basename(test_results_path),
                         test_results_path)
    else:
      # The outputs should be in an out directory defined by
      # TEST_RESULTS_DIR_NAME.
      test_results_path = None
      for relative_path in sorted(task_result.outputs.keys()):
        if relative_path.startswith(
            self.m.testing_requests.TEST_RESULTS_DIR_NAME + '/'):
          test_results_path = str(
              task_result.output_dir.join(
                  self.m.testing_requests.TEST_RESULTS_DIR_NAME))
          break
      assert test_results_path, (
          'test results not found amongst outputs of task %s: %s' %
          (task_result.name, task_result.outputs))
      self.m.file.move(step_name, source=test_results_path, dest=directory)

    # This is only needed for the recipe tests. file.listdir() doesn't mock the
    # existence of the paths it returns, so we must add it separately.
    # We add summary_path because we check for its existence in
    # FuchsiaTestResults._parse_summary().
    summary_path = directory.join(TEST_SUMMARY_JSON)
    outputs = self.m.file.listdir('get extracted files', directory)
    if summary_path in outputs:
      self.m.path.mock_add_paths(summary_path)

  def deprecated_test(self,
                      debug_symbol_url,
                      device_type,
                      orchestration_inputs,
                      max_attempts=0,
                      rerun_budget_secs=None):
    """Tests a Fuchsia build on the specified device with retries.

    Expects the build and artifacts to be at the same place they were at
    the end of the build.

    Args:
      debug_symbol_url (str): A GCS URL hosting debug symbols.
      device_type (str): Used as swarming device_type dimension.
      orchestration_inputs (TestOrchestrationInputs): the bits of data
          needed to orchestrate testing.
      max_attempts (int): The tests will be run repeatedly until either
        max_attempts is hit or all tests pass.
      rerun_budget_secs (int): Will run tests repeatedly until this budget is
        consumed. If set, max_attempts is ignored.

    Returns:
      A swarming_retry.Task representing completed testing swarming tasks.
    """
    present = True
    launch_deadline_time = None
    if rerun_budget_secs:
      # If we have a rerun deadline, we want to run the tests as many times as
      # possible within that time regardless of whether the tasks pass or fail,
      # so we don't care about setting a max number of attempts.
      max_attempts = float('inf')
      # Presenting results is currently slow due to inefficiencies in
      # the recipe engine. For builds that have rerun_budget_secs enabled,
      # we only care about consuming the data after it's been uploaded, not
      # from the Milo build page, so skip presentation.
      present = False
      launch_deadline_time = self.m.time.time() + rerun_budget_secs
    task = Task(
        request=orchestration_inputs.task_requests[0],
        api=self.m,
        symbolize_tool=orchestration_inputs.symbolize_tool,
        llvm_symbolizer=orchestration_inputs.llvm_symbolizer,
        debug_symbol_url=debug_symbol_url,
        tefmocheck=orchestration_inputs.tefmocheck,
        minfs=orchestration_inputs.minfs,
        legacy_qemu=self.m.emu.is_emulator_type(device_type),
        launch_deadline_time=launch_deadline_time)
    self._swarming_retry_tasks = [task]
    self.m.swarming_retry.run_tasks(
        tasks=[task],
        collect_output_dir=self.m.path.mkdtemp('swarming'),
        max_attempts=max_attempts,
    )
    if present:
      self.m.swarming_retry.present_tasks(tasks=self._swarming_retry_tasks)
    return task

  def final_results(self, tasks):
    """Returns the FuchsiaTestResults from the final attempt of each Task."""
    return [
        t.attempts[-1].test_results
        for t in tasks
        if t.attempts[-1].test_results
    ]

  def test_in_shards(self,
                     debug_symbol_url,
                     max_attempts,
                     orchestration_inputs,
                     rerun_budget_secs=None,
                     runs_per_shard=1):
    """Tests a Fuchsia build by sharding.

    Expects the build and artifacts to be at the same place they were at
    the end of the build.

    Args:
      debug_symbol_url (str): A GCS URL hosting debug symbols.
      max_attempts (int): Maximum number of attempts before marking a shard
        as failed.
      orchestration_inputs (TestOrchestrationInputs): Build artifacts needed
        for testing.
      rerun_budget_secs (int): Will run tests repeatedly until this budget is.
        consumed. If set, max_attempts is ignored.
      runs_per_shard (int): Number of times to run each shard.

    Returns:
      A list of swarming_retry.Tasks representing the completed test
      tasks that were not subject to an infra failure.
    """
    # If no shards have been provided, then we have successfully run the empty
    # set of tests.
    if not orchestration_inputs.task_requests:
      return []

    self.m.minfs.minfs_path = orchestration_inputs.minfs

    test_runner = _ShardedTestRunner(
        self.m,
        debug_symbol_url=debug_symbol_url,
        llvm_symbolizer=orchestration_inputs.llvm_symbolizer,
        max_attempts=max_attempts,
        rerun_budget_secs=rerun_budget_secs,
        swarming_output_dir=self.m.path.mkdtemp('swarming'),
        symbolize_tool=orchestration_inputs.symbolize_tool,
        task_requests=orchestration_inputs.task_requests * runs_per_shard,
        tefmocheck=orchestration_inputs.tefmocheck,
    )
    self._swarming_retry_tasks = test_runner.run_tests()
    return self._swarming_retry_tasks

  def raise_failures(self):
    if self._swarming_retry_tasks:
      self.m.swarming_retry.raise_failures(self._swarming_retry_tasks)

  def match_special_failure(self, output, test_output=False):
    """Check the given string for known special failure patterns.
    Args:
      output (str): the output to search.
      test_output (bool): whether the output is that from a test, in which case
        specific failure modes are excluded, as they may result from an
        intentional assertion or death test case.

    Returns:
      None or a string that can be used in `failure_reason`.
    """
    failure_strings = SPECIAL_FAILURE_LOG_STRINGS
    if test_output:
      failure_strings = filter(
          lambda s: s not in
          SPECIAL_FAILURE_LOG_STRINGS_POSSIBLY_FOUND_IN_TESTS, failure_strings)

    for s in failure_strings:
      if s in output:
        return s
    for regex in SPECIAL_FAILURE_LOG_PATTERNS:  # pragma: nocover
      match = regex.search(output)
      if match:
        return match.group(0)
    return None
