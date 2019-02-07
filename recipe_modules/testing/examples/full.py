# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from contextlib import contextmanager

from recipe_engine.config import Enum, List, ReturnSchema, Single
from recipe_engine.recipe_api import Property

import re

DEPS = [
    'infra/build',
    'infra/checkout',
    'infra/testing',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/step',
]

PROPERTIES = {
    'with_summary':
        Property(
            kind=bool,
            help='Whether the output contains summary',
            default=False),
}

SUMMARY_JSON = {
    'tests': [{
        'name': '[START_DIR]/hello1',
        'output_file': 'hello.out',
        'result': 'FAIL',
    },
              {
                  'name': '[START_DIR]/hello2',
                  'output_file': 'hello.out',
                  'result': 'PASS',
              }],
    'outputs': {
        'goodbye-txt': 'goodbye.txt'
    }
}


def RunSteps(api, with_summary):
  checkout = api.checkout.CheckoutResults(
      api=api,
      root_dir=api.path['start_dir'],
      snapshot_file=None,
      is_from_snapshot=False)
  build = api.build.deprecated_build(
      build_dir=api.path['start_dir'].join('out'),
      checkout=checkout,
      target='x64',
      build_type='debug',
      packages=['topaz/packages/default'],
  )
  api.testing.test_on_host(build)

  if with_summary:
    outputs = {
        'summary.json': api.json.dumps(SUMMARY_JSON),
        'goodbye.txt': 'goodbye.txt',
        'hello.out': 'hello.out',
    }
  else:
    outputs = {}
  test_results = api.testing.FuchsiaTestResults(
      name='result.name',
      build_dir=build.fuchsia_build_dir,
      results_dir=api.path['start_dir'].join('tests', 'results_dir'),
      zircon_kernel_log='Fake logs',
      outputs=outputs,
      api=api,
      checkout_root=api.path['start_dir'],
      symbolizer_output=api.path['cleanup'].join('symbolizer-output.json'),
  )
  test_results.name
  test_results.build_dir
  test_results.results_dir
  test_results.outputs
  test_results.raw_summary
  test_results.summary
  test_results.passed_test_outputs
  test_results.failed_test_outputs
  test_results.checkout_root
  test_results.upload_results('gcs_bucket', process_coverage_data=True)
  test_results.raise_failures()


def GenTests(api):
  yield api.test('default')
  yield (api.test('with_summary') + api.properties(with_summary=True))
