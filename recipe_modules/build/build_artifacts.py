# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import collections


class TestOrchestrationInputs(object):
    """Data used to orchestrate testing."""

    # Constant shared between recipes that produce and consume.
    # Property that holds the isolate hash of the test orchestration inputs.
    HASH_PROPERTY = "test_orchestration_inputs_hash"

    # Same as HASH_PROPERTY, but this is used for the "without CL" build of
    # Fuchsia (the build without the CL under test being applied) when
    # perfcompare mode is enabled.
    HASH_PROPERTY_WITHOUT_CL = "test_orchestration_inputs_hash_without_cl"

    # IsolatedLayout describes the directory structure to use when isolating
    # TestOrchestrationInputs. Equivalent layouts must be used to isolate
    # and download.
    IsolatedLayout = collections.namedtuple(
        "IsolatedLayout",
        (
            "covargs",
            "generated_sources",
            "llvm_cov",
            "llvm_profdata",
            "llvm_symbolizer",
            "minfs",
            "perfcompare",
            "symbolize_tool",
            "task_requests",
            "tefmocheck",
        ),
    )

    DEFAULT_ISOLATED_LAYOUT = IsolatedLayout(
        covargs="covargs",
        generated_sources="generated_sources",
        llvm_cov="llvm_cov",
        llvm_profdata="llvm_profdata",
        llvm_symbolizer="llvm-symbolizer",
        minfs="minfs",
        perfcompare="perfcompare",
        symbolize_tool="symbolize_tool",
        task_requests="task_requests.json",
        tefmocheck="tefmocheck",
    )

    def __init__(
        self,
        covargs,
        # generated_sources should be a list of file paths relative to the
        # generated_sources_root.
        generated_sources,
        generated_sources_root,
        llvm_cov,
        llvm_profdata,
        llvm_symbolizer,
        minfs,
        perfcompare,
        symbolize_tool,
        task_requests,
        tefmocheck,
    ):
        # TODO(garymm): Take in an API object here rather than in the
        # member functions, and hide this constructor behind a function
        # in build/api.py. That will prevent the calling recipes from
        # needing to depend on all the transitive dependencies of this
        # code. See comment in docstring of TestOrchestrationInputs.isolate()
        # for more on that.
        self.covargs = covargs
        self.generated_sources = generated_sources
        self.generated_sources_root = generated_sources_root
        self.llvm_cov = llvm_cov
        self.llvm_profdata = llvm_profdata
        self.llvm_symbolizer = llvm_symbolizer
        self.minfs = minfs
        self.perfcompare = perfcompare
        self.symbolize_tool = symbolize_tool
        self.task_requests = task_requests
        self.tefmocheck = tefmocheck
        self._layout = self.DEFAULT_ISOLATED_LAYOUT
        self._task_requests_file = None

    @classmethod
    def property_name(cls, without_cl):
        if without_cl:
            return cls.HASH_PROPERTY_WITHOUT_CL
        else:
            return cls.HASH_PROPERTY

    @classmethod
    def from_build_results(
        cls, build_results, task_requests, include_generated_sources=False
    ):
        generated_sources = []
        if include_generated_sources:
            generated_sources = build_results.generated_sources
        return cls(
            build_results.tool("covargs"),
            generated_sources,
            build_results.checkout_root,
            build_results.tool("llvm-cov"),
            build_results.tool("llvm-profdata"),
            build_results.llvm_symbolizer,
            build_results.minfs,
            build_results.tool("perfcompare"),
            build_results.tool("symbolize"),
            task_requests,
            # tefmocheck tool is run by the fuchsia/fuchsia recipe, which always
            # runs on Linux, even if this code is running on another OS.
            build_results.tool("tefmocheck", os="linux"),
        )

    @classmethod
    def download(cls, api, isolated_hash):
        """Downloads an isolated containing TestOrchestrationInputs.

        Args:
          isolated_hash (string): The isolated hash to fetch.

        Returns:
          A TestOrchestrationInputs object.
        """
        with api.step.nest("download test orchestration inputs"):
            return cls._Isolator(api, cls.DEFAULT_ISOLATED_LAYOUT).download(
                isolated_hash
            )

    def isolate(self, api):
        """Uploads to isolate.

        Args:
          api: magic recipe engine API object.
               Note: because of the way DEPs stuff works, the api object gets the
               deps of the calling recipe, NOT the deps listed in
               build/__init__.py.

        Returns:
          (str) Isolated hash.
        """
        with api.step.nest("isolate test orchestration inputs"):
            task_requests_data = [r.to_jsonish() for r in self.task_requests]
            temp_dir = api.path.mkdtemp("test-orchestration-inputs")
            self._task_requests_file = temp_dir.join(self._layout.task_requests)
            api.file.write_json(
                "write %s" % self._layout.task_requests,
                data=task_requests_data,
                dest=self._task_requests_file,
                indent=2,
            )
            return self._Isolator(api, self._layout).isolate(self)

    class _Isolator(object):
        """Isolator isolates and downloads TestOrchestrationInputs."""

        def __init__(self, api, layout):
            self._api = api
            self._layout = layout

        def download(self, isolated_hash):
            """Downloads an isolated containing TestOrchestrationInputs.

            Args:
              isolated_hash (string): The isolated hash to fetch.

            Returns:
              A TestOrchestrationInputs object.
            """
            download_dir = self._api.path.mkdtemp("test-orchestration-inputs")
            self._api.isolated.download(
                "download test orchestration inputs",
                isolated_hash=isolated_hash,
                output_dir=download_dir,
            )

            task_requests_json = self._api.json.read(
                "load task requests", download_dir.join(self._layout.task_requests)
            ).json.output
            task_requests_json = task_requests_json or []
            task_requests = [
                self._api.swarming.task_request_from_jsonish(r)
                for r in task_requests_json
            ]

            generated_sources = []
            for path in self._api.file.listdir(
                "load generated sources",
                download_dir.join(self._layout.generated_sources),
                recursive=True,
                test_data=["out/default/hi.txt", "out/default/bye.txt"],
            ):
                self._api.path.mock_add_paths(path)
                generated_sources.append(
                    self._api.path.relpath(
                        path, download_dir.join(self._layout.generated_sources)
                    ),
                )

            return TestOrchestrationInputs(
                download_dir.join(self._layout.covargs),
                generated_sources,
                download_dir.join(self._layout.generated_sources),
                download_dir.join(self._layout.llvm_cov),
                download_dir.join(self._layout.llvm_profdata),
                download_dir.join(self._layout.llvm_symbolizer),
                download_dir.join(self._layout.minfs),
                download_dir.join(self._layout.perfcompare),
                download_dir.join(self._layout.symbolize_tool),
                task_requests,
                download_dir.join(self._layout.tefmocheck),
            )

        def isolate(self, inputs):
            """Isolates BuildArtifacts according to this Isolator's layout.

            Args:
              inputs (TestOrchestrationInputs):
                The TestOrchestrationInputs to isolate.

            Returns:
              A string isolated ID hash.
            """
            root = self._api.path.mkdtemp("test_orchestration_inputs")
            symlink_tree = self._api.file.symlink_tree(root)
            self._symlink(symlink_tree, self._layout, inputs, root)
            symlink_tree.create_links("create_links")
            isolated = self._api.isolated.isolated(root)
            isolated.add_dir(root)
            return isolated.archive("isolate")

        def _symlink(self, symlink_tree, layout, inputs, root):
            """Adds TestOrchestrationInputs to a SymlinkTree.

            Args:
              symlink_tree (SymlinkTree): The tree of symlinks to write to.
              layout (_Layout): The layout to use for the symlinks.
              inputs (TestOrchestrationInputs): provide paths to add to symlink tree.
              root (Path): Root of symlink_tree
            """
            symlink_tree.register_link(
                linkname=root.join(layout.covargs), target=inputs.covargs,
            )
            for path in inputs.generated_sources:
                symlink_tree.register_link(
                    linkname=root.join(layout.generated_sources, path),
                    target=inputs.generated_sources_root.join(path),
                )
            symlink_tree.register_link(
                linkname=root.join(layout.llvm_cov), target=inputs.llvm_cov,
            )
            symlink_tree.register_link(
                linkname=root.join(layout.llvm_profdata), target=inputs.llvm_profdata,
            )
            symlink_tree.register_link(
                linkname=root.join(layout.llvm_symbolizer),
                target=inputs.llvm_symbolizer,
            )
            symlink_tree.register_link(
                linkname=root.join(layout.minfs), target=inputs.minfs,
            )
            symlink_tree.register_link(
                linkname=root.join(layout.perfcompare), target=inputs.perfcompare,
            )
            symlink_tree.register_link(
                linkname=root.join(layout.symbolize_tool), target=inputs.symbolize_tool,
            )
            symlink_tree.register_link(
                linkname=root.join(layout.task_requests),
                target=inputs._task_requests_file,
            )
            # TODO(fxbug.dev/52175): Remove condition.
            if inputs.tefmocheck:
                symlink_tree.register_link(
                    linkname=root.join(layout.tefmocheck), target=inputs.tefmocheck,
                )
