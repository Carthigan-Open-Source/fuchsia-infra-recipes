# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# Must keep this file or else recipe engine complains that FuchsiaApi has no
# test coverage.


# pylint:disable=unused-argument
def RunSteps(api):
  pass


def GenTests(api):
  yield api.test('basic')
