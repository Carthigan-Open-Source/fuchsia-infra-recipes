# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
from recipe_engine import recipe_api

import collections
import os

# Host architecture -> number of bits -> host platform name.
# Add to this dictionary as we support building on more devices.
HOST_PLATFORMS = {
    'intel': {
        64: 'x64',
    },
}


class FuchsiaTestResults(object):
  """Represents the result of testing of a Fuchsia build."""

  # Constants representing the result of running a test. These enumerate the
  # values of the 'results' field of the entries in the summary.json file
  # obtained from the target device.
  _TEST_RESULT_PASS = 'PASS'
  _TEST_RESULT_FAIL = 'FAIL'

  def __init__(self,
               name,
               build_dir,
               results_dir,
               zircon_kernel_log,
               outputs,
               api,
               checkout_root,
               symbolizer_output=None):
    self._name = name
    self._build_dir = build_dir
    self._results_dir = results_dir
    self._zircon_kernel_log = zircon_kernel_log
    self._outputs = outputs
    self._api = api
    self._symbolizer_output = symbolizer_output
    self._checkout_root = checkout_root

    # Default to empty values if the summary file is missing.
    if 'summary.json' in outputs:
      # Cache the summary file if present.
      self._raw_summary = outputs['summary.json']
      # TODO(kjharland): Raise explicit step failure when parsing fails so
      # that it's clear that the summary file is malformed.
      self._summary = api.json.loads(outputs['summary.json'])
      api.testing._analyze_test_results(self)
    else:
      self._raw_summary = ''
      self._summary = {}

  @property
  def name(self):
    """The unique name for this set of test results."""
    return self._name

  @property
  def build_dir(self):
    """A path to the build directory for symbolization artifacts."""
    return self._build_dir

  @property
  def results_dir(self):
    """A path to the directory that contains test results."""
    return self._results_dir

  @property
  def outputs(self):
    """A dict that maps test outputs to their contents.

    The output paths are relative paths to files containing stdout+stderr data
    and the values are strings containing those contents.
    """
    return self._outputs

  @property
  def raw_summary(self):
    """The raw contents of the JSON summary file or "" if missing."""
    return self._raw_summary

  @property
  def summary(self):
    """The parsed summary file as a Dict or {} if missing."""
    return self._summary

  @property
  def passed_test_outputs(self):
    """All entries in |self.outputs| for tests that passed."""
    return self._filter_outputs_by_test_result(self._TEST_RESULT_PASS)

  @property
  def failed_test_outputs(self):
    """All entries in |self.outputs| for tests that failed."""
    return self._filter_outputs_by_test_result(self._TEST_RESULT_FAIL)

  @property
  def checkout_root(self):
    """The Fuchsia checkout root."""
    return self._checkout_root

  def _filter_outputs_by_test_result(self, result):
    """Returns all entries in |self.outputs| whose result is |result|.

    Args:
      result (String): one of the _TEST_RESULT_* constants from this class.

    Returns:
      A dict whose keys are paths to the files containing each test's
      stderr+stdout data and whose values are strings containing those
      contents.
    """
    matches = collections.OrderedDict()
    # TODO(kjharland): Sort test names first.
    for test in self.summary.get('tests', ()):
      if test['result'] == result:
        # By convention we use the full path to the test binary as the 'name'
        # field in the summary.  The 'output_file' field is a path to the file
        # containing the stderr+stdout data for the test, and we inline the
        # contents of that file as the value in the returned dict.
        matches[test['name']] = self.outputs[test['output_file']]

    return matches

  def upload_results(self, gcs_bucket, process_coverage_data):
    """Upload select test results (e.g., coverage data) to a given GCS bucket."""
    assert gcs_bucket
    if process_coverage_data:
      assert self._symbolizer_output
      self._api.testing._process_coverage(self, gcs_bucket,
                                          self._symbolizer_output)

  def raise_failures(self):
    """Raises a step failure if there were test failures."""
    if not self._summary:
      # Halt with step failure if summary file is missing.
      raise self._api.step.StepFailure(
          'Test summary JSON not found, see kernel log for details')

    failed_tests = self.failed_test_outputs.keys()
    if failed_tests:
      # Halt with a step failure.
      raise self._api.step.StepFailure('Test failure(s): ' +
                                       ', '.join(failed_tests))


class FuchsiaTestApi(recipe_api.RecipeApi):
  """An abstraction over how Jiri checkouts are created during Fuchsia CI/CQ builds."""

  FuchsiaTestResults = FuchsiaTestResults

  def __init__(self, *args, **kwargs):
    super(FuchsiaTestApi, self).__init__(*args, **kwargs)

  @property
  def results_dir_on_host(self):
    """The directory on host to which host and target test results will be written.

    Target test results will be copied over to this location and host test
    results will be written here. Host and target tests on should write to
    separate subdirectories so as not to collide.
    """
    return self.m.path['cleanup'].join('test_results')

  def _analyze_test_results(self, test_results):
    """Analyzes test results represented by FuchsiaTestResults objects
    Logs individual test results in separate steps.

    Args:
      test_results (FuchsiaTestResults): Fuchsia test result object
    """
    assert test_results.summary
    with self.m.step.nest('%s test results' % test_results.name):
      # Log the summary file's contents.
      raw_summary_log = test_results.raw_summary.split('\n')
      self.m.step.active_result.presentation.logs[
          'summary.json'] = raw_summary_log

      # Log the contents of each output file mentioned in the summary.
      # Note this assumes the outputs are all valid unicode (See IN-656).
      for output_name, output_path in test_results.summary.get('outputs',
                                                               {}).iteritems():
        output_str = test_results.outputs[output_path]
        self.m.step.active_result.presentation.logs[output_name] = (
            output_str.split('\n'))

      root_dir = str(test_results.checkout_root)

      def report_test_result(test, output, passed):
        # For host paths, replace the Fuchsia root with '//', the standard
        # shorthand used in GN and documentation.
        if test.startswith(root_dir):
          test = '//%s' % os.path.relpath(test, root_dir)
        step_result = self.m.step(test, None)
        step_result.presentation.logs['stdio'] = output.split('\n')
        if not passed:
          step_result.presentation.status = self.m.step.FAILURE

      for test, output in test_results.failed_test_outputs.iteritems():
        report_test_result(test, output, passed=False)
      with self.m.step.nest('all passed tests'):
        for test, output in test_results.passed_test_outputs.iteritems():
          report_test_result(test, output, passed=True)

  def _process_coverage(self, test_results, gcs_bucket, symbolizer_output):
    self.m.gsutil.ensure_gsutil()

    with self.m.context(infra_steps=True):
      cipd_dir = self.m.path['cleanup'].join('cipd')
      pkgs = self.m.cipd.EnsureFile()
      pkgs.add_package('fuchsia/tools/covargs/${platform}', 'latest')
      self.m.cipd.ensure(cipd_dir, pkgs)

    host_platform = HOST_PLATFORMS[self.m.platform.arch][self.m.platform.bits]
    downloads_dir = test_results.checkout_root.join('zircon', 'prebuilt',
                                                    'downloads')
    clang_dir = downloads_dir.join('clang', 'bin')

    output_dir = self.m.path['cleanup'].join('coverage')
    self.m.step(
        'covargs',
        [
            cipd_dir.join('covargs'),
            '-summary',
            test_results.results_dir.join('summary.json'),
            # TODO: this is already in build_results, maybe we should pass it
            # to this method rather than constructing it manually.
            '-ids',
            test_results.build_dir.join('ids.txt'),
            '-symbolize-dump',
            symbolizer_output,
            '-output-dir',
            output_dir,
            '-llvm-profdata',
            clang_dir.join('llvm-profdata'),
            '-llvm-cov',
            clang_dir.join('llvm-cov'),
        ])

    # TODO: move this into gsutil module/deduplicate this with other GCS logic
    dst = 'builds/%s/coverage' % self.m.buildbucket.build_id
    step_result = self.m.gsutil(
        'cp',
        '-r',
        '-z',
        'html',
        '-a',
        'public-read',
        output_dir,
        'gs://%s/%s' % (gcs_bucket, dst),
        name='upload coverage',
        multithreaded=True)
    step_result.presentation.links['index.html'] = self.m.gsutil._http_url(
        gcs_bucket, self.m.gsutil.join(dst, 'index.html'), True)

  def test_on_host(self, build):
    """Tests a Fuchsia build from the host machine.

    Args:
      build (FuchsiaBuildResults): The Fuchsia build to test.

    Returns:
      A FuchsiaTestResults representing the completed test.
    """
    runtests = build.zircon_build_dir.join('tools', 'runtests')
    host_test_dir = build.fuchsia_build_dir.join('host_tests')

    # Write test results to the 'host' subdirectory of |results_dir_on_host|
    # so as not to collide with target test results.
    test_results_dir = self.results_dir_on_host.join('host')

    # The following executes a script that (1) sets sanitizer-related environment
    # variables, given a path to the clang pre-built binaries as its first
    # argument, and then (2) executes the remaining arguments as an appended
    # command.
    host_platform = HOST_PLATFORMS[self.m.platform.arch][self.m.platform.bits]
    set_vars_and_run_cmd = [
        build.checkout_root.join('build', 'gn_run_binary.sh'),
        build.checkout_root.join(
            'buildtools', '%s-%s' % (self.m.platform.name, host_platform),
            'clang', 'bin'),
    ]

    # Allow the runtests invocation to fail without resulting in a step failure.
    # The relevant, individual test failures will be reported during the
    # processing of summary.json - and an early step failure will prevent this.
    self.m.step(
        'run host tests',
        set_vars_and_run_cmd + [
            runtests,
            '-o',
            self.m.raw_io.output_dir(leak_to=test_results_dir),
            host_test_dir,
        ],
        ok_ret='any')

    # Extract test results.
    test_results_map = self.m.step.active_result.raw_io.output_dir
    return self.m.testing.FuchsiaTestResults(
        name='host',
        build_dir=build.fuchsia_build_dir,
        results_dir=test_results_dir,
        zircon_kernel_log=None,  # We did not run tests on target.
        outputs=test_results_map,
        api=self.m,
        checkout_root=build.checkout_root,
    )
