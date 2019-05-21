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
  assert api.experimental.builder_tester
  assert api.experimental.resultstore
  assert api.experimental.ssh_into_qemu
  assert api.experimental.upload_test_outputs
  assert api.experimental.serial_log


def GenTests(api):
  yield api.test('basic') + api.properties(**dict({
      'experimental.builder_tester': True,
      'experimental.resultstore': True,
      'experimental.ssh_into_qemu': True,
      'experimental.upload_test_outputs': True,
      'experimental.serial_log': True,
  }))
