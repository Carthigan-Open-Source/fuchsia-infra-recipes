# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Container, Iterable
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api

if TYPE_CHECKING:
    from . import DEPS, TEST_API


class KytheApi(recipe_api.RecipeApi):
    """KytheApi provides support for extracting and uploading KZIPs using Kythe tools."""

    m: DEPS
    test_api: TEST_API

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.kythe_dir: config_types.Path | None = None

    def _ensure(self) -> None:
        if self.kythe_dir:
            return

        # Fetch kythe binaries from CIPD
        start_dir = self.m.path.start_dir
        kythe_dir = start_dir / "kythe"
        # Can't use parens around with statement arguments.
        with self.m.step.nest("ensure kythe"):
            with self.m.context(infra_steps=True):
                pkgs = self.m.cipd.EnsureFile()
                pkgs.add_package("infra/3pp/tools/kythe", "version:3@v0.0.72", "kythe")
                self.m.cipd.ensure(start_dir, pkgs)
                self.kythe_dir = kythe_dir

    def _merge_kzips(
        self,
        name: str,
        kzips: Iterable[config_types.Path],
        output_path: config_types.Path,
    ) -> None:
        assert self.kythe_dir is not None
        self.m.step(
            "make kzip executable",
            ["chmod", "+x", self.kythe_dir.joinpath("tools", "kzip")],
        )
        cmd = [
            self.kythe_dir.joinpath("tools", "kzip"),
            "merge",
            "-encoding",
            "PROTO",
            "-output",
            output_path,
        ]
        for kzip in kzips:
            cmd.append(str(kzip))
        self.m.step(name, cmd)

    def _extract_cxx_kzips(
        self,
        compdb_path: config_types.Path,
        checkout_dir: config_types.Path,
        build_dir: config_types.Path,
        kzip_dir: config_types.Path,
        corpus: str,
        vnames_path: config_types.Path | str | None,
    ) -> None:
        assert self.kythe_dir is not None
        # The version of Kythe we're using was built with glibc versions newer than the one we
        # use at runtime in infra (2.31). The binaries in the kythe version require glibc versions
        # between 2.32 and 2.39. Kythe doesn't currently distribute statically-linked binaries.
        # So the currently distributed Kythe binaries don't run on our infra images easily.

        # An older approach to this issue simply uploaded copies of newer glibc versions and
        # LD_PRELOAD_PATH'd the Kythe binary we ran with the newer versions of glibc. That's brittle
        # and scary for a variety of reasons (compatibility, freakish errors, etc.), so instead
        # we spin up a docker container which has a newer version of glibc instead.
        # We then run that docker container with bind mounts to the directories the kythe binaries
        # need, including the output directory (`kzip_dir`)

        # First, set up the tools we need to pass to the docker container

        # By default, CIPD installation creates a tree of symlinks to files in a package,
        # instead of a tree of the files themselves. This behavior is configurable, but only by the
        # _uploader_ of the CIPD package, which in this case is Chromium. Additionally, the actual
        # directory full of files that CIPD creates is protected by unix permissions.
        # Soooo.... copy the runextractor and cxx_extractor files out of their symlinks,
        # then pass them as individual file mounts to the docker container.
        tempdir = self.m.path.mkdtemp("docker-mounts")

        runextractor_path = self.kythe_dir / "tools" / "runextractor"
        real_runextractor_path = tempdir / "runextractor"
        self.m.step(
            "copy runextractor",
            ["cp", runextractor_path, real_runextractor_path],
        )
        self.m.step(
            "make runextractor executable",
            ["chmod", "+x", real_runextractor_path],
        )

        cxx_extractor_path = self.kythe_dir / "extractors" / "cxx_extractor"
        real_cxx_extractor_path = tempdir / "cxx_extractor"
        self.m.step(
            "copy cxx_extractor",
            ["cp", cxx_extractor_path, real_cxx_extractor_path],
        )
        self.m.step(
            "make cxx_extractor executable",
            [
                "chmod",
                "+x",
                real_cxx_extractor_path,
            ],
        )

        # Set up the docker environment
        env = {
            "KYTHE_CORPUS": corpus,
            "KYTHE_OUTPUT_DIRECTORY": kzip_dir,
            "KYTHE_ROOT_DIRECTORY": checkout_dir,
        }
        if vnames_path:
            env["KYTHE_VNAMES"] = vnames_path
        mount_points = [
            (real_runextractor_path, real_runextractor_path),
            (real_cxx_extractor_path, real_cxx_extractor_path),
            (checkout_dir, checkout_dir),
            (build_dir, build_dir),
            (kzip_dir, kzip_dir),
            (compdb_path, compdb_path),
        ]

        # TODO(fxbug.dev/56412): Address the ~3% of ~30k compile
        # commands in fuchsia.git that fail to extract with kythe's
        # tool. Allow non-zero exit status in case some compilations
        # fail, because `runextractor` produces valid output for all
        # the commands that succeed and returns exit code 1 if any fail.
        docker_image = "ubuntu@sha256:6015f66923d7afbc53558d7ccffd325d43b4e249f41a6e93eef074c9505d2233"
        with self.m.docker.create(docker_image):
            self.m.docker.run(
                image=docker_image,
                cmd_args=[
                    real_runextractor_path,
                    "compdb",
                    "-extractor",
                    real_cxx_extractor_path,
                    "-path",
                    compdb_path,
                ],
                dir_mapping=mount_points,
                env=env,
                ok_ret=(0, 1),
                cwd=build_dir,
            )

    def _extract_rust_kzips(
        self,
        kzip_dir: config_types.Path,
        checkout_dir: config_types.Path,
        vnames_path: config_types.Path | str | None,
        corpus: str,
    ) -> None:
        assert self.kythe_dir is not None
        self.m.step(
            "make rustproject_extractor executable",
            [
                "chmod",
                "+x",
                self.kythe_dir.joinpath("extractors", "rustproject_extractor"),
            ],
        )
        self.m.step(
            "extract Rust kzips",
            [
                self.kythe_dir.joinpath("extractors", "rustproject_extractor"),
                f"-corpus={corpus}",
                f"-output={kzip_dir}/fuchsia.rust.kzip",
                f"-vnames_json_path={vnames_path}",
                f"-root={checkout_dir}",
                f"-project_json={checkout_dir}/rust-project.json",
            ],
        )

    def _validate(self, kzip_path: config_types.Path) -> None:
        assert self.kythe_dir is not None
        info = self.m.step(
            "validate kzip",
            [self.kythe_dir.joinpath("tools", "kzip"), "info", "--input", kzip_path],
            stdout=self.m.json.output(),
        ).stdout
        if info is None:
            raise self.m.step.StepFailure(
                "kzip validation failed: no stdout from `kzip info`"
            )
        errors = info.get("critical_kzip_errors", [])
        if errors:
            raise self.m.step.StepFailure("kzip validation failed")

    def extract_and_upload(
        self,
        checkout_dir: config_types.Path,
        build_dir: config_types.Path,
        corpus: str,
        gcs_bucket: str,
        gcs_filename: str,
        langs: Container[str] = ("cxx", "rust"),
        compdb_path: config_types.Path | None = None,
        vnames_path: config_types.Path | str | None = None,
    ) -> None:
        if compdb_path is None:
            compdb_path = build_dir / "compile_commands.json"

        self._ensure()

        # Run `runextractor` on compile_commands.json
        kzip_dir = self.m.path.start_dir / "kythe-output"
        self.m.file.ensure_directory("kzip directory", kzip_dir)
        with self.m.context(cwd=build_dir):
            if "cxx" in langs:
                self._extract_cxx_kzips(
                    compdb_path, checkout_dir, build_dir, kzip_dir, corpus, vnames_path
                )
            if "rust" in langs:
                self._extract_rust_kzips(kzip_dir, checkout_dir, vnames_path, corpus)

        # Merge kzips
        kzips = self.m.file.glob_paths("glob kzips", kzip_dir, "*.kzip")
        kzip_path = kzip_dir / "merged.kzip"

        # First merge kzips in groups of 10k, to avoid overflowing the allowed
        # buffer for command line arguments.
        partitions = 0
        partition_size = 10000
        intermediary_kzips = []
        while partitions * partition_size < len(kzips):
            already_merged = partitions * partition_size
            to_be_merged = already_merged + partition_size
            intermediary_kzip = kzip_dir / f"intermediate_{partitions}.kzip"
            intermediary_kzips.append(intermediary_kzip)
            self._merge_kzips(
                f"merge next {partition_size} kzips (total {to_be_merged})",
                kzips[already_merged:to_be_merged],
                intermediary_kzip,
            )
            partitions += 1

        # Then merge those resulting kzips together.
        self._merge_kzips("merge into final kzip", intermediary_kzips, kzip_path)

        self._validate(kzip_path)

        # Upload merged kzip to the GCS bucket where kythe expects to find it,
        # so that it can be indexed
        self.m.gsutil.upload(
            gcs_bucket,  # bucket
            kzip_path,  # source
            gcs_filename,  # dest
            name="upload kzip",
        )
