# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    'fuchsia/fxt',
]


def RunSteps(api):
  api.fxt.launch(
      'launch tests',
      bucket='foo-bucket',
      uuid='123456',
      name='test-name',
      projects=['test-project1', 'test-project2'])
  api.fxt.monitor('monitor tests', request_id='request-id')


def GenTests(api):
  yield api.test('basic')
