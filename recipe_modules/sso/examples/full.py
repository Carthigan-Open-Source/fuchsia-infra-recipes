# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

DEPS = [
    'sso',
    'recipe_engine/properties',
]


PROPERTIES = {
    'remote': Property(
        kind=str,
        default=None,
        help='Remote repository URL.',
    ),
}


def RunSteps(api, remote):
  # Get https URL from SSO URL.
  api.sso.sso_to_https(remote)


def GenTests(api):
  yield (
      api.test('basic') +
      api.properties(
          remote='sso://fuchsia/topaz',
      )
  )
  yield (
      api.test('do_nothing') +
      api.properties(
          remote='https://fuchsia.googlesource.com/topaz',
      )
  )
