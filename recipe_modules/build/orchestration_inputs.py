# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import collections

import attr

from recipe_engine.config_types import Path

# IsolatedLayout describes the directory structure to use when isolating
# TestOrchestrationInputs. Equivalent layouts must be used to isolate
# and download.
_IsolatedLayout = collections.namedtuple(
    "IsolatedLayout",
    (
        "covargs",
        "generated_sources",
        "llvm_cov",
        "llvm_profdata",
        "llvm_symbolizer",
        "minfs",
        "perfcompare",
        "resultdb",
        "symbolize_tool",
        "task_requests",
        "tefmocheck",
    ),
)


@attr.s
class _TestOrchestrationInputs(object):
    """Data used to orchestrate testing."""

    _api = attr.ib()
    covargs = attr.ib(type=Path)
    # generated_sources should be a list of file paths relative to the
    # generated_sources_root.
    generated_sources = attr.ib(type=list)
    generated_sources_root = attr.ib(type=Path)
    llvm_cov = attr.ib(type=Path)
    llvm_profdata = attr.ib(type=Path)
    llvm_symbolizer = attr.ib(type=Path)
    minfs = attr.ib(type=Path)
    perfcompare = attr.ib(type=Path)
    resultdb = attr.ib(type=Path)
    symbolize_tool = attr.ib(type=Path)
    task_requests = attr.ib(type=list)
    tefmocheck = attr.ib(type=Path)
    _task_requests_file = attr.ib(init=False, default=None)

    _ISOLATED_LAYOUT = _IsolatedLayout(
        covargs="covargs",
        generated_sources="generated_sources",
        llvm_cov="llvm_cov",
        llvm_profdata="llvm_profdata",
        llvm_symbolizer="llvm-symbolizer",
        minfs="minfs",
        perfcompare="perfcompare",
        resultdb="resultdb",
        symbolize_tool="symbolize_tool",
        task_requests="task_requests.json",
        tefmocheck="tefmocheck",
    )

    # Constant shared between recipes that produce and consume.
    # Property that holds the isolate hash of the test orchestration inputs.
    HASH_PROPERTY = "test_orchestration_inputs_hash"

    # Same as HASH_PROPERTY, but this is used for the "without CL" build of
    # Fuchsia (the build without the CL under test being applied) when
    # perfcompare mode is enabled.
    HASH_PROPERTY_WITHOUT_CL = "test_orchestration_inputs_hash_without_cl"

    @classmethod
    def from_build_results(
        cls, api, build_results, task_requests, include_generated_sources=False
    ):
        generated_sources = []
        if include_generated_sources:
            generated_sources = build_results.generated_sources
        return cls(
            api,
            build_results.tool("covargs"),
            generated_sources,
            build_results.checkout_root,
            build_results.tool("llvm-cov"),
            build_results.tool("llvm-profdata"),
            build_results.llvm_symbolizer,
            build_results.minfs,
            build_results.tool("perfcompare"),
            build_results.tool("resultdb"),
            build_results.tool("symbolize"),
            task_requests,
            # tefmocheck tool is run by the fuchsia/fuchsia recipe, which always
            # runs on Linux, even if this code is running on another OS.
            build_results.tool("tefmocheck", cpu="x64", os="linux"),
        )

    @classmethod
    def download(cls, api, isolated_hash):
        """Downloads an isolated containing TestOrchestrationInputs.

        Args:
            api (RecipeApi): The api to use for downloading the inputs.
            isolated_hash (string): The isolated hash to fetch.

        Returns:
            A TestOrchestrationInputs object.
        """
        with api.step.nest("download test orchestration inputs"):
            download_dir = api.path.mkdtemp("test-orchestration-inputs")
            api.isolated.download(
                "download test orchestration inputs",
                isolated_hash=isolated_hash,
                output_dir=download_dir,
            )

            task_requests_json = api.json.read(
                "load task requests",
                download_dir.join(cls._ISOLATED_LAYOUT.task_requests),
            ).json.output
            task_requests_json = task_requests_json or []
            task_requests = [
                api.swarming.task_request_from_jsonish(r) for r in task_requests_json
            ]

            generated_sources = []
            for path in api.file.listdir(
                "load generated sources",
                download_dir.join(cls._ISOLATED_LAYOUT.generated_sources),
                recursive=True,
                test_data=["out/default/hi.txt", "out/default/bye.txt"],
            ):
                api.path.mock_add_paths(path)
                generated_sources.append(
                    api.path.relpath(
                        path, download_dir.join(cls._ISOLATED_LAYOUT.generated_sources)
                    ),
                )

            return cls(
                api,
                download_dir.join(cls._ISOLATED_LAYOUT.covargs),
                generated_sources,
                download_dir.join(cls._ISOLATED_LAYOUT.generated_sources),
                download_dir.join(cls._ISOLATED_LAYOUT.llvm_cov),
                download_dir.join(cls._ISOLATED_LAYOUT.llvm_profdata),
                download_dir.join(cls._ISOLATED_LAYOUT.llvm_symbolizer),
                download_dir.join(cls._ISOLATED_LAYOUT.minfs),
                download_dir.join(cls._ISOLATED_LAYOUT.perfcompare),
                download_dir.join(cls._ISOLATED_LAYOUT.resultdb),
                download_dir.join(cls._ISOLATED_LAYOUT.symbolize_tool),
                task_requests,
                download_dir.join(cls._ISOLATED_LAYOUT.tefmocheck),
            )

    def isolate(self):
        """Uploads to isolate.

        Returns:
          (str) Isolated hash.
        """
        with self._api.step.nest("isolate test orchestration inputs"):
            task_requests_data = [r.to_jsonish() for r in self.task_requests]
            temp_dir = self._api.path.mkdtemp("test-orchestration-inputs")
            self._task_requests_file = temp_dir.join(
                self._ISOLATED_LAYOUT.task_requests
            )
            self._api.file.write_json(
                "write %s" % self._ISOLATED_LAYOUT.task_requests,
                data=task_requests_data,
                dest=self._task_requests_file,
                indent=2,
            )
            root = self._api.path.mkdtemp("test_orchestration_inputs")
            symlink_tree = self._api.file.symlink_tree(root)
            self._symlink(symlink_tree, root)
            symlink_tree.create_links("create_links")
            isolated = self._api.isolated.isolated(root)
            isolated.add_dir(root)
            return isolated.archive("isolate")

    def _symlink(self, symlink_tree, root):
        """Adds TestOrchestrationInputs to a SymlinkTree.

        Args:
            symlink_tree (SymlinkTree): The tree of symlinks to write to.
            root (Path): Root of symlink_tree
        """
        symlink_tree.register_link(
            linkname=root.join(self._ISOLATED_LAYOUT.covargs), target=self.covargs,
        )
        for path in self.generated_sources:
            symlink_tree.register_link(
                linkname=root.join(self._ISOLATED_LAYOUT.generated_sources, path),
                target=self.generated_sources_root.join(path),
            )
        symlink_tree.register_link(
            linkname=root.join(self._ISOLATED_LAYOUT.llvm_cov), target=self.llvm_cov,
        )
        symlink_tree.register_link(
            linkname=root.join(self._ISOLATED_LAYOUT.llvm_profdata),
            target=self.llvm_profdata,
        )
        symlink_tree.register_link(
            linkname=root.join(self._ISOLATED_LAYOUT.llvm_symbolizer),
            target=self.llvm_symbolizer,
        )
        symlink_tree.register_link(
            linkname=root.join(self._ISOLATED_LAYOUT.minfs), target=self.minfs,
        )
        symlink_tree.register_link(
            linkname=root.join(self._ISOLATED_LAYOUT.perfcompare),
            target=self.perfcompare,
        )
        symlink_tree.register_link(
            linkname=root.join(self._ISOLATED_LAYOUT.resultdb), target=self.resultdb,
        )
        symlink_tree.register_link(
            linkname=root.join(self._ISOLATED_LAYOUT.symbolize_tool),
            target=self.symbolize_tool,
        )
        symlink_tree.register_link(
            linkname=root.join(self._ISOLATED_LAYOUT.task_requests),
            target=self._task_requests_file,
        )
        symlink_tree.register_link(
            linkname=root.join(self._ISOLATED_LAYOUT.tefmocheck),
            target=self.tefmocheck,
        )
