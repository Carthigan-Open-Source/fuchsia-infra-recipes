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
    self._size = None

  @property
  def required_size(self):
    """The size in bytes that the paved image would require.

    Only supported for sparse images.
    """
    if not self._size:
      basename = self._api.path.basename(self._path)
      size_result = self._api.step(
          '%s size' % basename,
          [self._tool, self._path, 'size'],
          stdout=self._api.raw_io.output(),
          step_test_data=lambda: self._api.raw_io.test_api.stream_output('123'))
      self._size = int(size_result.stdout)

    return self._size
