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
TESTSHARDER_CIPD_VERSION = 'git_revision:6e2c0271863f939f68b46673e2f5305b674219ec'

class Test(object):
  """Represents a test defined within the Fuchsia project."""

  @staticmethod
  def from_jsonish(jsond):
    """Creates a new Test from a JSON-compatible dict."""
    return Test(
        name=jsond['name'],
        location=jsond['location'],
        os=jsond['os'],
        cmd=jsond.get('command', []),
        deps=jsond.get('deps', []),
    )

  def __init__(self, name, location, os, cmd=None, deps=None):
    """Initializes a Test.

    Args:
      name (str): The name of the test.
      location (str): The path to the test.
    """
    self.name = name
    self.location = location
    self.os = os
    self.cmd = cmd
    self.deps = deps

  def render_to_jsonish(self):
    """Returns a JSON-compatible dict representing the Test.

    The format follows the format of testsharder.Test found here:
    https://fuchsia.googlesource.com/tools/+/master/testsharder/test_spec.go
    """
    return {
        'name': self.name,
        'location': self.location,
        'command': self.cmd,
        'os': self.os,
        'deps': self.deps,
    }

class Shard(object):
  """Represents a shard of several tests with one common environment."""

  @staticmethod
  def from_jsonish(jsond):
    """Creates a new Shard from a JSON-compatible Python dict."""
    return Shard(
        name=jsond['name'],
        tests=[Test.from_jsonish(test) for test in jsond['tests']],
        dimensions=jsond['environment']['dimensions'],
    )

  def __init__(self, name, tests, dimensions):
    """Initializes a Shard.

    Args:
      name (str): The name of the shard.
      tests (seq[Test]): A sequence of tests.
      dimensions (dict[str]str): A dictionary of Swarming dimensions, mapping
        name to value.
    """
    self.name=name
    self.tests=tests
    self._dimensions = dimensions

  def __getattr__(self, dimension):
    """Returns the value of a given dimension is set in the shard; else, None."""
    return self._dimensions.get(dimension)

  def render_to_jsonish(self):
    """Returns a JSON-compatible dict representing the Shard.

    The format follows the format os testsharder.Shard found here:
    https://fuchsia.googlesource.com/tools/+/master/testsharder/shard.go
    """
    return {
        'name': self.name,
        'tests': [test.render_to_jsonish() for test in self.tests],
        'environment': { 'dimensions': self._dimensions },
    }


class TestsharderApi(recipe_api.RecipeApi):
  """Module for interacting with the Testsharder tool.

  The testsharder tool accepts a set of test specifications and produces
  a file containing shards of execution.
  """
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
               label='',
               output_file=None):
    """Executes the testsharder tool.

    Args:
      step_name (str): name of the step.
      build_dir (Path): path to a Fuchsia build directory root, in
        which GN has been run (ninja need not have been executed).
      label (str): a label on which to filter test specs.
      output_file (Path): optional file path to leak output to.

    Returns:
      A list of Shards, each representing one test shard.
    """
    self._ensure_testsharder()
    cmd = [
        self._testsharder_path,
        '-build-dir', build_dir,
        '-output-file', self.m.json.output(leak_to=output_file),
    ]
    if label:
      cmd += ['-label', label]
    result = self.m.step(step_name, cmd).json.output
    return [Shard.from_jsonish(shard) for shard in result]
