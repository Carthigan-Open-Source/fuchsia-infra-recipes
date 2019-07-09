# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""
Recipe module that wraps the testsharder tool, which searches a Fuchsia
build for test specifications and groups them into shards.

The tool assigns a unique name to each produced shard.

Testsharder tool:
https://fuchsia.googlesource.com/tools/+/master/cmd/testsharder/
"""

from recipe_engine import recipe_api

# Test the fuchsia recipe locally or with led when updating this pin.
TESTSHARDER_CIPD_VERSION = 'git_revision:e53a7a8417bc4073d92d5f0fd138cd53acdb1143'


class Test(object):
  """Represents a test defined within the Fuchsia project."""

  @staticmethod
  def from_jsonish(jsond):
    """Creates a new Test from a JSON-compatible dict."""
    return Test(
        # TODO(IN-819): entries in pseudo_tests don't contribute a `name` field;
        # fallback to location for as long as pseud_tests.json exists.
        name=jsond.get('name', jsond.get('location')),
        # TODO(joshuaseaton): Delete location lookup once the build has stopped
        # emitting that key.
        path=jsond.get('path', jsond.get('location')),
        os=jsond['os'],
        command=jsond.get('command', []),
        deps=jsond.get('deps', []),
    )

  def __init__(self, name, path, os, command=None, deps=None):
    """Initializes a Test.

    Args:
      name (str): The name of the test.
      path (str): The path to the test.
      os (str): The OS on which the test is intended to run.
      command (list(str)): The command used to invoke the test.
      deps (list(str)): The runtime dependencies of the test given as
        relative paths within the build directory. This field only makes sense
        for Linux and Mac tests.
    """
    assert isinstance(name, str)
    self._name = name
    assert isinstance(path, str)
    self._path = path
    assert os in ['fuchsia', 'linux', 'mac'], 'OS "%s" is not supported' % os
    self._os = os
    command = command or []
    assert all(isinstance(e, str) for e in command)
    self._command = command
    deps = deps or []
    assert all(isinstance(dep, str) for dep in deps)
    self._deps = deps

  @property
  def name(self):
    """The name (str) of the test."""
    return self._name

  @property
  def path(self):
    """The path (str) to the test.

    In the case of Fuchsia, this a path on target; in the case of Linux and
    Mac, the path is on disk, relative to the build directory."""
    return self._path

  @property
  def os(self):
    """The OS (str) on which the test is intended to run.

    Returns one of "fuchsia", "linux", or "mac".
    """
    return self._os

  @property
  def command(self):
    """The command (list(str)) used to invoke the test."""
    return self._command

  @property
  def deps(self):
    """The runtime dependencies (list(str)) of the test.

    The dependencies are given as relative paths within the build directory and
    are only specified when test's OS is Linux or Mac."""
    return self._deps

  def render_to_jsonish(self):
    """Returns a JSON-compatible dict representing the Test.

    The format follows the format of testsharder.Test found here:
    https://fuchsia.googlesource.com/tools/+/master/testsharder/test_spec.go
    """
    ret = {
        'name': self.name,
        'path': self.path,
        'os': self.os,
    }
    if self.command:
      ret['command'] = self.command
    if self.deps:
      ret['deps'] = self.deps
    return ret


class Shard(object):
  """Represents a shard of several tests with one common environment."""

  @staticmethod
  def from_jsonish(jsond):
    """Creates a new Shard from a JSON-compatible Python dict."""
    return Shard(
        name=jsond['name'],
        tests=[Test.from_jsonish(test) for test in jsond['tests']],
        dimensions=jsond['environment']['dimensions'],
        service_account=jsond['environment'].get('service_account', ''))

  def __init__(self, name, tests, dimensions, service_account=''):
    """Initializes a Shard.

    Args:
      name (str): The name of the shard.
      tests (seq[Test]): A sequence of tests.
      dimensions (dict[str]str): A dictionary of Swarming dimensions, mapping
        name to value.
      service_account (str): A service account to be attached to a swarming
        task when this shard is run.
    """
    assert isinstance(name, str)
    self._name = name
    self._tests = tests
    self._dimensions = {}
    for k, v in dimensions.iteritems():
      assert isinstance(k, str)
      self._dimensions[k] = str(v)
    self._service_account = service_account

  @property
  def name(self):
    """The name (str) of the shard."""
    return self._name

  @property
  def tests(self):
    """The list of tests (list(Test)) in the shard."""
    return self._tests

  @property
  def dimensions(self):
    """The Swarming dimensions (dict[str]str) specified by the shard."""
    return self._dimensions.copy()

  def __getattr__(self, dimension):
    """Returns the value of a given dimension is set in the shard; else, None."""
    return self._dimensions.get(dimension)

  @property
  def targets_fuchsia(self):
    """Returns whether the shard of tests is meant to run on or against fuchsia."""
    return self.os not in ['Linux', 'Mac']

  @property
  def service_account(self):
    """Returns any service account (string) to be attached to a swarming
      task when this shard is run. Empty if unset."""
    return self._service_account

  def render_to_jsonish(self):
    """Returns a JSON-compatible dict representing the Shard.

    The format follows the format os testsharder.Shard found here:
    https://fuchsia.googlesource.com/tools/+/master/testsharder/shard.go
    """
    ret = {
        'name': self.name,
        'tests': [test.render_to_jsonish() for test in self.tests],
        'environment': {
            'dimensions': self.dimensions
        },
    }
    if self.service_account:
      ret['service_account'] = self.service_account
    return ret


class TestsharderApi(recipe_api.RecipeApi):
  """Module for interacting with the Testsharder tool.

  The testsharder tool accepts a set of test specifications and produces
  a file containing shards of execution.
  """
  Test = Test
  Shard = Shard

  def __init__(self, *args, **kwargs):
    super(TestsharderApi, self).__init__(*args, **kwargs)
    self._testsharder_path = None

  def _ensure_testsharder(self):
    if not self._testsharder_path:
      with self.m.step.nest('ensure_testsharder'):
        with self.m.context(infra_steps=True):
          pkgs = self.m.cipd.EnsureFile()
          pkgs.add_package('fuchsia/tools/testsharder/${platform}',
                           TESTSHARDER_CIPD_VERSION)
          cipd_dir = self.m.path['start_dir'].join('cipd', 'testsharder')
          self.m.cipd.ensure(cipd_dir, pkgs)
          self._testsharder_path = cipd_dir.join('testsharder')

  def execute(self,
              step_name,
              build_dir,
              tags=(),
              mode=None,
              output_file=None,
              multipliers=None):
    """Executes the testsharder tool.

    Args:
      step_name (str): name of the step.
      build_dir (Path): path to a Fuchsia build directory root, in
        which GN has been run (ninja need not have been executed).
      tags (list(str)): tags on which to filter test specs.
      mode (str|None): mode in which the testsharder may run (e.g.,
        normal or restricted); if None, the default normal mode will
        be used.
        See https://fuchsia.googlesource.com/tools/+/master/testsharder/mode.go
        for more details.
      output_file (Path): optional file path to leak output to.
      multipliers (Path|None): path of a json manifest specifying tests to run
        multiple times; if supplied, new shards will be created to run them.

    Returns:
      A list of Shards, each representing one test shard.
    """
    self._ensure_testsharder()
    cmd = [
        self._testsharder_path,
        '-build-dir',
        build_dir,
        '-output-file',
        self.m.json.output(leak_to=output_file),
        # Hard-coded because we think it will work well enough for all
        # builders. If we need to tweak it per builder it can be made an
        # argument to execute(). Ideally the infrastructure would shard based
        # on expected execution duration.
        '-max-shard-size',
        200
    ]
    if multipliers:
      cmd += ['-multipliers', multipliers]
    for tag in tags:
      cmd += ['-tag', tag]
    if mode:
      cmd += ['-mode', mode]
    result = self.m.step(step_name, cmd).json.output
    return [Shard.from_jsonish(shard) for shard in result]
