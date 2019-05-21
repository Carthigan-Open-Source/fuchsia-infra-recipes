# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from contextlib import contextmanager

from recipe_engine import recipe_api

import collections
import os
import re
import pipes


class ExperimentalApi(recipe_api.RecipeApi):
  """Experimental Fuchsia flags.

  This module is a collection of read-only flags that builders may set to opt-in to
  specific experimental features.  It is a standalone module so that other modules can
  depend on feature flags without creating circular dependencies, and so that different
  recipes can opt-in to the same experiments.

  Using explicit property flags prevents accidental breakages that arise from making
  assumptions about whether a specific feature should be enabled based on some other
  recipe-specific properties.

  New experiments should only be added to this module with an attached Bug.  When an
  experiment is "launched", meaning all existing builders are stable using the experiment
  in production, it should be deleted from this module.
  """

  def __init__(self, builder_tester, resultstore, ssh_into_qemu,
               upload_test_outputs, serial_log, *args, **kwargs):
    super(ExperimentalApi, self).__init__(*args, **kwargs)
    self._builder_tester = builder_tester
    self._resultstore = resultstore
    self._ssh_into_qemu = ssh_into_qemu
    self._upload_test_outputs = upload_test_outputs
    self._serial_log = serial_log

  # IN-785
  @property
  def builder_tester(self):
    return self._builder_tester

  # IN-888
  @property
  def resultstore(self):
    return self._resultstore

  # IN-1160
  @property
  def ssh_into_qemu(self):
    return self._ssh_into_qemu

  # IN-1077
  @property
  def upload_test_outputs(self):
    return self._upload_test_outputs

  # IN-354
  @property
  def serial_log(self):
    return self._serial_log
