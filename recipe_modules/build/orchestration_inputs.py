# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import attr

from recipe_engine.config_types import Path

from PB.go.fuchsia.dev.fuchsia.tools.integration.fint.proto import (
    set_artifacts as fint_set_artifacts_pb2,
)

# The path to the generated sources dir within an isolate archive.
GENERATED_SOURCES_DIR = "generated_sources"
# The path to the serialized task requests an isolate archive.
TASK_REQUESTS_JSON = "task_requests.json"

FINT_SET_METADATA_JSON = "fint_set_metadata.json"
TRIAGE_SOURCES_JSON = "triage_sources.json"


def tool_attrib(tool, linux_x64=False, isolate_path=None, **kwargs):
    """Declare a tool to include in the test orchestration inputs.

    Args:
        tool (str): Will be passed to build_results.tool() to get the path to
            the tool when uploading to isolate.
        linux_x64 (bool): Whether the tool is only run by the orchestrator
            builder, which always runs on a Linux x64 bot.
        isolate_path (str): The relative path to the tool in an Isolate
            archive. Defaults to the value of `tool`.
        **kwargs (dict): Passed through to attr.ib().
    """
    if not isolate_path:
        isolate_path = tool

    tool_kwargs = {"name": tool}
    if linux_x64:
        # Orchestrator builders always run on x64 Linux, regardless of the
        # OS/arch that the subbuild runs on.
        tool_kwargs.update(cpu="x64", os="linux")

    metadata = {"tool_kwargs": tool_kwargs, "isolate_path": isolate_path}
    return attr.ib(metadata=metadata, **kwargs)


@attr.s
class _TestOrchestrationInputs(object):
    """Data used to orchestrate testing."""

    _api = attr.ib()
    # A list of swarming.TaskRequests that the orchestrator should launch.
    # It will be serialized to a JSON file for transfer via Isolate.
    task_requests = attr.ib(type=list)
    fint_set_metadata = attr.ib(type=fint_set_artifacts_pb2.SetArtifacts.Metadata)
    # generated_sources should be a list of file paths relative to the
    # generated_sources_root.
    generated_sources = attr.ib(type=list)
    generated_sources_root = attr.ib(type=Path)
    triage_sources = attr.ib(type=list)
    triage_sources_root = attr.ib(type=Path)

    # Tools that will be copied to the orchestrator via Isolate.
    # These should really all be linux_x64=True, but on Mac builders we don't have
    # access to linux_x64 versions of some of the tools, and we get away with it
    # because the tools aren't actually needed by the orchestrator.
    covargs = tool_attrib(tool="covargs", linux_x64=True)
    llvm_cov = tool_attrib(tool="llvm-cov", isolate_path="llvm_cov")
    llvm_profdata = tool_attrib(tool="llvm-profdata", isolate_path="llvm_profdata")
    llvm_symbolizer = tool_attrib(tool="llvm-symbolizer")
    perfcompare = tool_attrib(tool="perfcompare")
    symbolizer_tool = tool_attrib(tool="symbolizer", isolate_path="symbolizer_tool")
    resultdb = tool_attrib(tool="resultdb", linux_x64=True)
    tefmocheck = tool_attrib(tool="tefmocheck", linux_x64=True)
    triage = tool_attrib(tool="triage", linux_x64=True)

    # Constant shared between recipes that produce and consume.
    # Property that holds the cas digest of the test orchestration inputs.
    DIGEST_PROPERTY = "test_orchestration_inputs_digest"

    # Same as DIGEST_PROPERTY, but this is used for the "without CL" build of
    # Fuchsia (the build without the CL under test being applied) when
    # perfcompare mode is enabled.
    DIGEST_PROPERTY_WITHOUT_CL = "test_orchestration_inputs_digest_without_cl"

    # TODO(fxbug.dev/62939): Remove when migration is complete.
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
        kwargs = dict(
            api=api,
            generated_sources=(
                build_results.generated_sources if include_generated_sources else []
            ),
            task_requests=task_requests,
            fint_set_metadata=build_results.set_metadata,
            generated_sources_root=build_results.checkout.root_dir,
            triage_sources=build_results.triage_sources,
            triage_sources_root=build_results.checkout.root_dir,
        )
        for attrib in attr.fields(cls):
            tool_kwargs = attrib.metadata.get("tool_kwargs")
            if tool_kwargs is None:
                continue
            kwargs[attrib.name] = build_results.tool(**tool_kwargs)
        return cls(**kwargs)

    @classmethod
    def download(cls, api, isolated_hash):
        """Downloads an isolated containing TestOrchestrationInputs.

        Args:
            api (RecipeApi): The api to use for downloading the inputs.
            isolated_hash (string): The isolated hash to fetch.

        Returns:
            A TestOrchestrationInputs object.
        """
        kwargs = dict(api=api)

        with api.step.nest("download test orchestration inputs"):
            download_dir = api.path.mkdtemp("test-orchestration-inputs")
            api.archive.download(
                step_name="download test orchestration inputs",
                isolated_hash=isolated_hash,
                output_dir=download_dir,
            )

            task_requests_json = (
                api.file.read_json(
                    "load task requests",
                    download_dir.join(TASK_REQUESTS_JSON),
                )
                or []
            )
            kwargs["task_requests"] = [
                api.swarming.task_request_from_jsonish(r) for r in task_requests_json
            ]

            kwargs["fint_set_metadata"] = api.file.read_proto(
                "load fint set metadata",
                download_dir.join(FINT_SET_METADATA_JSON),
                fint_set_artifacts_pb2.SetArtifacts.Metadata,
                codec="JSONPB",
                test_proto=fint_set_artifacts_pb2.SetArtifacts.Metadata(
                    target_arch="x64",
                    board="board.gni",
                    product="product.gni",
                    optimize="debug",
                ),
            )

            generated_sources_root = download_dir.join(GENERATED_SOURCES_DIR)
            generated_sources = []
            for path in api.file.listdir(
                "load generated sources",
                generated_sources_root,
                recursive=True,
                test_data=["out/default/hi.txt", "out/default/bye.txt"],
            ):
                api.path.mock_add_paths(path)
                generated_sources.append(api.path.relpath(path, generated_sources_root))

            kwargs.update(
                generated_sources=generated_sources,
                generated_sources_root=generated_sources_root,
            )
            triage_sources_json = (
                api.file.read_json(
                    "load triage sources",
                    download_dir.join(TRIAGE_SOURCES_JSON),
                )
                or []
            )
            kwargs.update(
                triage_sources=[
                    download_dir.join(path) for path in triage_sources_json
                ],
                triage_sources_root=download_dir,
            )

        for attrib in attr.fields(cls):
            isolate_path = attrib.metadata.get("isolate_path")
            if not isolate_path:
                continue
            kwargs[attrib.name.lstrip("_")] = download_dir.join(isolate_path)

        return cls(**kwargs)

    def isolate(self):
        """Uploads to isolate.

        Returns:
          (str) Isolated hash or cas digest.
        """
        with self._api.step.nest("isolate test orchestration inputs"):
            root = self._api.path.mkdtemp("test_orchestration_inputs")
            symlink_tree = self._api.archive.tree(root)
            self._symlink(symlink_tree, root)
            symlink_tree.create_links("create links")
            hash_or_digest = self._api.archive.upload(root)
            if self._api.experimental.rbe_cas:
                # When using CAS, files are copied into the tree instead of
                # linked, so remove the tree after uploading it to save disk
                # space.
                self._api.file.rmtree("remove archive tree", root)
            return hash_or_digest

    def _symlink(self, symlink_tree, root):
        """Adds TestOrchestrationInputs to a SymlinkTree.

        Args:
            symlink_tree (SymlinkTree): The tree of symlinks to write to.
            root (Path): Root of symlink_tree
        """
        for path in self.generated_sources:
            symlink_tree.register_link(
                linkname=root.join(GENERATED_SOURCES_DIR, path),
                target=self.generated_sources_root.join(path),
            )
        for path in self.triage_sources:
            symlink_tree.register_link(
                linkname=root.join(path),
                target=self.triage_sources_root.join(path),
            )

        temp_dir = self._api.path.mkdtemp("test-orchestration-inputs")

        task_requests_file = temp_dir.join(TASK_REQUESTS_JSON)
        self._api.file.write_json(
            "write %s" % TASK_REQUESTS_JSON,
            data=[r.to_jsonish() for r in self.task_requests],
            dest=task_requests_file,
            indent=2,
        )
        symlink_tree.register_link(
            linkname=root.join(TASK_REQUESTS_JSON), target=task_requests_file
        )

        fint_set_metadata_file = temp_dir.join(FINT_SET_METADATA_JSON)
        self._api.file.write_proto(
            "write %s" % FINT_SET_METADATA_JSON,
            fint_set_metadata_file,
            self.fint_set_metadata,
            codec="JSONPB",
        )
        symlink_tree.register_link(
            linkname=root.join(FINT_SET_METADATA_JSON), target=fint_set_metadata_file
        )

        triage_sources_json = temp_dir.join(TRIAGE_SOURCES_JSON)
        self._api.file.write_json(
            "write %s" % TRIAGE_SOURCES_JSON,
            data=self.triage_sources,
            dest=triage_sources_json,
            indent=2,
        )
        symlink_tree.register_link(
            linkname=root.join(TRIAGE_SOURCES_JSON), target=triage_sources_json
        )

        for attrib in attr.fields(type(self)):
            isolate_path = attrib.metadata.get("isolate_path")
            target_path = getattr(self, attrib.name)
            if not target_path or not isolate_path:
                continue
            self._api.path.mock_add_paths(target_path)
            if self._api.path.exists(target_path):
                symlink_tree.register_link(
                    linkname=root.join(isolate_path), target=target_path
                )
