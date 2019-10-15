# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    'infra/experimental',
    'recipe_engine/properties',
]


def RunSteps(api):
  # Test that the opposite of whatever default is set in __init__.py is negated
  # for every experimental property, to prove the setter works.
  assert api.experimental.cipd_max_threads == 5
  assert api.experimental.resultstore
  assert api.experimental.ssh_into_qemu
  assert api.experimental.upload_test_outputs


def GenTests(api):
  yield api.test('basic') + api.properties(**dict({
      'experimental.cipd_max_threads': 5,
      'experimental.resultstore': True,
      'experimental.ssh_into_qemu': True,
      'experimental.upload_test_outputs': True,
  }))
