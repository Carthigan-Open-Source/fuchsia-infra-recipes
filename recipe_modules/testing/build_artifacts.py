# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from collections import namedtuple


# TODO(tonglisayhi): Isolate the required tools only instead of the entire fuchsia build directory
class BuildArtifacts(object):
  """The outputs of a Fuchsia build needed for testing.

  This object contains a collection of read-only paths to artifacts, tools, and metadata
  produced by a Fuchsia build. It is used to isolate and download this data for Tester
  builds.
  """

  # IsolatedLayout describes the directory structure to use when isolating
  # BuildArtifacts. If an IsolatedLayout is used to isolate BuildArtifacts, that
  # same IsolatedLayout should be used to download the inputs.
  IsolatedLayout = namedtuple(
      'IsolatedLayout',
      'fuchsia_build_dir symbolize_tool llvm_symbolizer llvm_profdata llvm_cov minfs zbi',
  )

  # The default layout to use when isolating BuildArtifacts. This results in the following
  # structure:
  #   ./
  #     fuchsia/
  #     symbolize_tool
  #     llvm_symbolizer
  #     llvm_profdata
  #     llvm_cov
  #     minfs
  #     zbi
  DEFAULT_ISOLATED_LAYOUT = IsolatedLayout(
      fuchsia_build_dir='fuchsia',
      symbolize_tool='symbolize_tool',
      llvm_symbolizer='llvm_symbolizer',
      llvm_profdata='llvm_profdata',
      llvm_cov='llvm_cov',
      minfs='minfs',
      zbi='zbi',
  )

  def __init__(self, fuchsia_build_dir, symbolize_tool, llvm_symbolizer,
               llvm_profdata, llvm_cov, minfs, zbi, target, variants,
               build_type, images):
    self._fuchsia_build_dir = fuchsia_build_dir
    self._symbolize_tool = symbolize_tool
    self._llvm_symbolizer = llvm_symbolizer
    self._llvm_profdata = llvm_profdata
    self._llvm_cov = llvm_cov
    self._minfs = minfs
    self._zbi = zbi
    self._target = target
    self._variants = variants
    self._build_type = build_type
    self._images = images

  @staticmethod
  def download(api, isolated_hash):
    """Restores BuildArtifacts from an isolated.

    Args:
      api (RecipeApi): The Recipe API.
      isolated_hash (string): The isolated hash to fetch.

    Returns:
      A BuildArtifacts object using the given layout.
    """
    return _Isolator(
        api, BuildArtifacts.DEFAULT_ISOLATED_LAYOUT).download(isolated_hash)

  def isolate(self, api):
    """Isolates these BuildArtifacts.

    Args:
      api (RecipeApi): The Recipe API.

    Returns:
      A string isolated ID hash.
    """
    return _Isolator(api, BuildArtifacts.DEFAULT_ISOLATED_LAYOUT).isolate(self)

  @property
  def fuchsia_build_dir(self):
    """The directory where Fuchsia build inputs may be found."""
    return self._fuchsia_build_dir

  @property
  def symbolize_tool(self):
    """The path to the symbolize tool."""
    return self._symbolize_tool

  @property
  def llvm_symbolizer(self):
    """The path to the llvm_symbolizer tool."""
    return self._llvm_symbolizer

  @property
  def llvm_profdata(self):
    """The path to the llvm_profdata tool."""
    return self._llvm_profdata

  @property
  def llvm_cov(self):
    """The path to the llvm_cov tool."""
    return self._llvm_cov

  @property
  def ids(self):
    """The path to the ids.txt file."""
    return self._fuchsia_build_dir.join('ids.txt')

  @property
  def minfs(self):
    """The path to the minfs tool."""
    return self._minfs

  @property
  def zbi(self):
    """The path to the zbi tool."""
    return self._zbi

  @property
  def target(self):
    """The target of this build."""
    return self._target

  @property
  def variants(self):
    """The variants of this build."""
    return self._variants

  @property
  def build_type(self):
    """The build_type of this build."""
    return self._build_type

  @property
  def images(self):
    """The images of this build."""
    return self._images


class _Isolator:
  """Isolator isolates and downloads Fuchsia BuildArtifacts"""

  def __init__(self, api, layout):
    self._api = api
    self._layout = layout

  def isolate(self, inputs):
    """Isolates BuildArtifacts according to this Isolator's layout.

    Args:
      buildArtifacts (BuildArtifacts): The BuildArtifacts to isolate.

    Returns:
      A string isolated ID hash.
    """
    root = self._api.path.mkdtemp('build_artifacts')
    symlink_tree = self._api.file.symlink_tree(root)
    self._symlink(symlink_tree, self._layout, inputs, root)
    symlink_tree.create_links('create_links')
    isolated = self._api.isolated.isolated(root)
    isolated.add_dir(root)
    return isolated.archive('isolate')

  def download(self, isolated_hash):
    """Downloads an isolated containing BuildArtifacts

    Args:
      isolated_hash (string): The isolated hash to fetch.

    Returns:
      A BuildArtifacts object using the given layout.
    """
    testerBuildInputDir = self._api.path['cleanup'].join('build_artifacts')
    self._api.isolated.download(
        'download build_artifacts',
        isolated_hash=isolated_hash,
        output_dir=testerBuildInputDir)
    return BuildArtifacts(
        fuchsia_build_dir=testerBuildInputDir.join(
            self._layout.fuchsia_build_dir),
        symbolize_tool=testerBuildInputDir.join(self._layout.symbolize_tool),
        llvm_symbolizer=testerBuildInputDir.join(self._layout.llvm_symbolizer),
        llvm_profdata=testerBuildInputDir.join(self._layout.llvm_profdata),
        llvm_cov=testerBuildInputDir.join(self._layout.llvm_cov),
        minfs=testerBuildInputDir.join(self._layout.minfs),
        zbi=testerBuildInputDir.join(self._layout.zbi),
        #TODO(tonglisayhi) in a follow up CL, fill the real value for the following 4 args
        target=None,
        variants=None,
        build_type=None,
        images=None,
    )

  def _symlink(self, symlink_tree, layout, inputs, root):
    """Adds these BuildArtifacts to a SymlinkTree.

    Args:
      symlink_tree (SymlinkTree): The tree of symlinks to write to.
      layout (_Layout): The layout to use for the symlinks.
      buildArtifacts (BuildArtifacts): buildArtifacts provide paths to add to symlink tree.
      root (Path): Root of symlink_tree
    """
    symlink_tree.register_link(
        linkname=root.join(layout.fuchsia_build_dir),
        target=inputs.fuchsia_build_dir,
    )
    symlink_tree.register_link(
        linkname=root.join(layout.symbolize_tool),
        target=inputs.symbolize_tool,
    )
    symlink_tree.register_link(
        linkname=root.join(layout.llvm_symbolizer),
        target=inputs.llvm_symbolizer,
    )
    symlink_tree.register_link(
        linkname=root.join(layout.llvm_profdata),
        target=inputs.llvm_profdata,
    )
    symlink_tree.register_link(
        linkname=root.join(layout.llvm_cov),
        target=inputs.llvm_cov,
    )
    symlink_tree.register_link(
        linkname=root.join(layout.minfs),
        target=inputs.minfs,
    )
    symlink_tree.register_link(
        linkname=root.join(layout.zbi),
        target=inputs.zbi,
    )
