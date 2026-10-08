# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from recipe_engine import recipe_api
from recipe_engine.config_types import Path

from PB.go.fuchsia.dev.fuchsia.tools.integration.fint.proto import (
    set_artifacts as fint_set_artifacts_pb2,
)

from RECIPE_MODULES.fuchsia.testsharder.api import Shard
from RECIPE_MODULES.recipe_engine.swarming.api import TaskRequest

if TYPE_CHECKING:
    from .api import FuchsiaBuildResults

# The path to the generated sources dir within a CAS archive.
GENERATED_SOURCES_DIR = "generated_sources"
# The path to the serialized task requests a CAS archive.
TASK_REQUESTS_JSON = "task_requests.json"
# The path to test shards within a CAS archive.
SHARDS_JSON = "shards.json"

FINT_SET_METADATA_JSON = "fint_set_metadata.json"
TRIAGE_SOURCES_JSON = "triage_sources.json"
CTF_FIDL_METHOD_SUMMARY_JSON = "ctf_fidl_method_summary.json"
TEFMOCHECK_CAS_MANIFEST_JSON = "tefmocheck_cas_manifest.json"


def tool_field(tool: str, linux_x64: bool = False, **kwargs: Any) -> Any:
    """Declare a tool to include in the test orchestration inputs.

    Args:
        tool (str): Will be passed to build_results.tool() to get the path to
            the tool when uploading to CAS.
        linux_x64 (bool): Whether the tool is only run by the orchestrator
            builder, which always runs on a Linux x64 bot.
        **kwargs (dict): Passed through to dataclasses.field().
    """
    tool_kwargs = {"name": tool}
    if linux_x64:
        # Orchestrator builders always run on x64 Linux, regardless of the
        # OS/arch that the subbuild runs on.
        tool_kwargs.update(cpu="x64", os="linux")

    metadata = {"tool_kwargs": tool_kwargs}
    return dataclasses.field(metadata=metadata, **kwargs)


@dataclasses.dataclass
class TestOrchestrationInputs:
    """Data used to orchestrate testing."""

    _api: recipe_api.RecipeApi
    # A list of swarming.TaskRequests that the orchestrator should launch.
    # It will be serialized to a JSON file for transfer via CAS.
    task_requests: list[TaskRequest]
    fint_set_metadata: fint_set_artifacts_pb2.SetArtifacts.Metadata
    # generated_sources should be a list of file paths relative to the
    # generated_sources_root.
    generated_sources: list
    generated_sources_root: Path
    triage_sources: list
    triage_sources_root: Path
    ctf_fidl_method_summary: list
    ctf_fidl_method_summary_root: Path
    shards: list[Shard]
    tefmocheck_config_sources: list
    tefmocheck_config_sources_root: Path

    # Tools that will be copied to the orchestrator via CAS.
    # These should really all be linux_x64=True, but on Mac builders we don't have
    # access to linux_x64 versions of some of the tools, and we get away with it
    # because the tools aren't actually needed by the orchestrator.
    covargs: Path = tool_field(tool="covargs", linux_x64=True)
    fidl_coverage_tool: Path = tool_field(tool="fidl_coverage")
    llvm_cov: Path = tool_field(tool="llvm-cov")
    llvm_profdata: Path = tool_field(tool="llvm-profdata")
    llvm_symbolizer: Path = tool_field(tool="llvm-symbolizer")
    perfcompare: Path = tool_field(tool="perfcompare")
    symbolizer_tool: Path = tool_field(tool="symbolizer")
    resultdb: Path = tool_field(tool="resultdb", linux_x64=True)
    tefmocheck: Path = tool_field(tool="tefmocheck", linux_x64=True)
    triage: Path = tool_field(tool="triage", linux_x64=True)
    test_filterer: Path = tool_field(tool="test_filterer", linux_x64=True)

    # Constant shared between recipes that produce and consume.
    # Property that holds the CAS digest of the test orchestration inputs.
    DIGEST_PROPERTY = "test_orchestration_inputs_digest"

    # Same as DIGEST_PROPERTY, but this is used for the "without CL" build of
    # Fuchsia (the build without the CL under test being applied) when
    # perfcompare mode is enabled.
    DIGEST_PROPERTY_WITHOUT_CL = "test_orchestration_inputs_digest_without_cl"

    @classmethod
    def from_build_results(
        cls,
        api: Any,
        build_results: FuchsiaBuildResults,
        task_requests: Sequence[TaskRequest],
        shards: Sequence[Shard],
        include_generated_sources: bool = False,
    ) -> TestOrchestrationInputs:
        kwargs = dict(
            _api=api,
            generated_sources=(
                build_results.generated_sources if include_generated_sources else []
            ),
            task_requests=task_requests,
            shards=shards,
            fint_set_metadata=build_results.set_metadata,
            generated_sources_root=build_results.checkout.root_dir,
            triage_sources=build_results.triage_sources,
            triage_sources_root=build_results.checkout.root_dir,
            ctf_fidl_method_summary=build_results.ctf_fidl_method_summary,
            ctf_fidl_method_summary_root=build_results.checkout.root_dir,
            tefmocheck_config_sources=build_results.gn_results.tefmocheck_config_sources,
            tefmocheck_config_sources_root=build_results.checkout.root_dir,
        )
        for field in dataclasses.fields(cls):
            tool_kwargs = field.metadata.get("tool_kwargs")
            if tool_kwargs is None:
                continue
            kwargs[field.name] = build_results.tool(**tool_kwargs)
        return cls(**kwargs)

    @classmethod
    def download(cls, api: Any, digest: str) -> TestOrchestrationInputs:
        """Downloads an archive containing TestOrchestrationInputs.

        Args:
            api (RecipeApi): The api to use for downloading the inputs.
            digest (string): The CAS digest to fetch.

        Returns:
            A TestOrchestrationInputs object.
        """
        kwargs = dict(_api=api)

        with api.step.nest("download test orchestration inputs"):
            download_dir = api.path.mkdtemp("test-orchestration-inputs")
            api.cas_util.download(
                step_name="download test orchestration inputs",
                digest=digest,
                output_dir=download_dir,
            )

            shards_json = (
                api.file.read_json(
                    "load shards",
                    download_dir / SHARDS_JSON,
                )
                or []
            )
            kwargs["shards"] = [Shard.from_jsonish(s) for s in shards_json]

            task_requests_json = (
                api.file.read_json(
                    "load task requests",
                    download_dir / TASK_REQUESTS_JSON,
                )
                or []
            )
            kwargs["task_requests"] = [
                api.swarming.task_request_from_jsonish(r) for r in task_requests_json
            ]

            kwargs["fint_set_metadata"] = api.file.read_proto(
                "load fint set metadata",
                download_dir / FINT_SET_METADATA_JSON,
                fint_set_artifacts_pb2.SetArtifacts.Metadata,
                codec=api.proto.JSONPB,
                test_proto=fint_set_artifacts_pb2.SetArtifacts.Metadata(
                    target_arch="x64",
                    board="board.gni",
                    product="product.gni",
                    compilation_mode="debug",
                ),
            )

            generated_sources_root = download_dir / GENERATED_SOURCES_DIR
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
                    download_dir / TRIAGE_SOURCES_JSON,
                )
                or []
            )
            kwargs.update(
                triage_sources=[download_dir / path for path in triage_sources_json],
                triage_sources_root=download_dir,
            )
            ctf_fidl_method_summary_json = (
                api.file.read_json(
                    "load ctf fidl method summary",
                    download_dir / CTF_FIDL_METHOD_SUMMARY_JSON,
                )
                or []
            )
            kwargs.update(
                ctf_fidl_method_summary=[
                    download_dir / path for path in ctf_fidl_method_summary_json
                ],
                ctf_fidl_method_summary_root=download_dir,
            )
            tefmocheck_cas_manifest_json = (
                api.file.read_json(
                    "load tefmocheck check config sources",
                    download_dir / TEFMOCHECK_CAS_MANIFEST_JSON,
                    test_data=["tools/testing/tefmocheck/check-configs.yaml"],
                )
                or []
            )
            kwargs.update(
                tefmocheck_config_sources=[
                    download_dir / path for path in tefmocheck_cas_manifest_json
                ],
                tefmocheck_config_sources_root=download_dir,
            )

        for field in dataclasses.fields(cls):
            tool_kwargs = field.metadata.get("tool_kwargs")
            if not tool_kwargs:
                continue
            kwargs[field.name.lstrip("_")] = download_dir / tool_kwargs["name"]

        return cls(**kwargs)

    def upload(self) -> str:
        """Uploads to CAS.

        Returns:
          (str) CAS digest.
        """
        with self._api.step.nest("upload test orchestration inputs"):
            root = self._construct_file_tree()
            digest = self._api.cas_util.upload(root)
            # When using CAS, files are copied into the tree instead of
            # linked, so remove the tree after uploading it to save disk
            # space.
            self._api.file.rmtree("remove archive tree", root)
            return digest

    def _construct_file_tree(self) -> Path:
        """Writes orchestration inputs to disk.

        Returns the path to the directory to which all the orchestration inputs
        were written. This directory will be uploaded to CAS and eventually
        downloaded and "deserialized" by `download()`.
        """
        root = self._api.path.mkdtemp("test_orchestration_inputs")
        symlink_tree = self._api.file.symlink_tree(root)

        for path in self.generated_sources:
            symlink_tree.register_link(
                linkname=root.joinpath(GENERATED_SOURCES_DIR, path),
                target=self.generated_sources_root / path,
            )
        for path in self.triage_sources:
            symlink_tree.register_link(
                linkname=root / path,
                target=self.triage_sources_root / path,
            )
        tefmocheck_rel_paths = []
        for path in self.tefmocheck_config_sources:
            rel_path = self._api.path.relpath(path, self.tefmocheck_config_sources_root)
            tefmocheck_rel_paths.append(rel_path)
            symlink_tree.register_link(
                linkname=root / rel_path,
                target=path,
            )
        for path in self.ctf_fidl_method_summary:
            complete_path = self.ctf_fidl_method_summary_root / path
            self._api.path.mock_add_paths(complete_path)
            if self._api.path.exists(complete_path):
                symlink_tree.register_link(
                    linkname=root / path,
                    target=complete_path,
                )

        self._api.file.write_json(
            f"write {SHARDS_JSON}",
            data=[s.to_jsonish() for s in self.shards],
            dest=root / SHARDS_JSON,
            indent=2,
        )

        self._api.file.write_json(
            f"write {TASK_REQUESTS_JSON}",
            data=[r.to_jsonish() for r in self.task_requests],
            dest=root / TASK_REQUESTS_JSON,
            indent=2,
        )
        self._api.file.write_proto(
            f"write {FINT_SET_METADATA_JSON}",
            proto_msg=self.fint_set_metadata,
            dest=root / FINT_SET_METADATA_JSON,
            codec=self._api.proto.JSONPB,
        )
        self._api.file.write_json(
            f"write {TRIAGE_SOURCES_JSON}",
            data=self.triage_sources,
            dest=root / TRIAGE_SOURCES_JSON,
            indent=2,
        )
        self._api.file.write_json(
            f"write {TEFMOCHECK_CAS_MANIFEST_JSON}",
            data=tefmocheck_rel_paths,
            dest=root / TEFMOCHECK_CAS_MANIFEST_JSON,
            indent=2,
        )
        self._api.file.write_json(
            f"write {CTF_FIDL_METHOD_SUMMARY_JSON}",
            data=self.ctf_fidl_method_summary,
            dest=root / CTF_FIDL_METHOD_SUMMARY_JSON,
            indent=2,
        )

        for field in dataclasses.fields(type(self)):
            tool_kwargs = field.metadata.get("tool_kwargs")
            target_path = getattr(self, field.name)
            if not target_path or not tool_kwargs:
                continue
            self._api.path.mock_add_paths(target_path)
            if self._api.path.exists(target_path):
                symlink_tree.register_link(
                    linkname=root / tool_kwargs["name"], target=target_path
                )

        symlink_tree.create_links("create links")
        return root
