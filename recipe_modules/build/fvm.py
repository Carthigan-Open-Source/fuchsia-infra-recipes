# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.


class FvmImage(object):
  """Represents an FVM (Fuchsia Volume Manager) image."""

  def __init__(self, api, path, fvm_tool):
    """
    Args:
      api (recipe_api.RecipeApi): A recipe API.
      path (Path): The path to the image.
      fvm_tool (Path): The path to the `fvm` tool.
    """
    self._api = api
    self._path = path
    self._tool = fvm_tool

  def extend_to(self, size):
    """Extends the size of the image.

    This operation is only valid for non-sparse images.

    Args:
      size (int): The size of the image to extend to.
    """
    assert size > 0, 'size must be positive'
    size_result = self._api.step(
        '%s extend' % self._api.path.basename(self._path),
        [self._tool, self._path, 'extend', '--length', size])
    return size_result
