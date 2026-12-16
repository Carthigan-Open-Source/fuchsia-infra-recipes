# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = (
    "https://chromium.googlesource.com/external/github.com/tensorflow/tensorflow"
)
REVISION = "bbed5f60cd2efbbc3f1032a4e7f9fe393a1760af"

FFT_REPOSITORY = (
    "https://fuchsia.googlesource.com/third_party/github.com/petewarden/OouraFFT"
)
FFT_TAG = "c6fd2dd6d21397baa6653139d31d84540d5449a2"

FARMHASH_REPOSITORY = (
    "https://fuchsia.googlesource.com/third_party/github.com/google/farmhash"
)
FARMHASH_TAG = "f5996d61e7d7352c06cc0598b7ae98b6e1adc75a"
ML_DTYPES_REPOSITORY = "https://github.com/jax-ml/ml_dtypes"
ML_DTYPES_REVISION = "780b6d0ee01ffbfac45f7ec5418bc08f2b166483"


class TensorFlow(ExternalProject):
    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    def build(
        self,
        target_triple: str,
        cmake_extra_args: Sequence[str] = (),
        cpuinfo_install_dir: Path | None = None,
        ruy_install_dir: Path | None = None,
        absl_install_dir: Path | None = None,
        eigen_install_dir: Path | None = None,
        neon2sse_install_dir: Path | None = None,
        flatbuffers_install_dir: Path | None = None,
        gemmlowp_install_dir: Path | None = None,
    ) -> Path:
        with self._api.step.nest("tensorflow"):
            ml_dtypes_src_dir, _ = self._api.git_checkout(
                "https://github.com/jax-ml/ml_dtypes",
                revision="780b6d0ee01ffbfac45f7ec5418bc08f2b166483",
                recursive=False,
                submodules=False,
            )
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                    "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG:BOOL=ON",
                    "-DTFLITE_ENABLE_INSTALL:BOOL=ON",
                    "-DTFLITE_ENABLE_XNNPACK:BOOL=OFF",
                    f"-DML_DTYPES_SOURCE_DIR={ml_dtypes_src_dir}",
                    f"-DOVERRIDABLE_FETCH_CONTENT_fft2d_GIT_REPOSITORY={FFT_REPOSITORY}",
                    f"-DOVERRIDABLE_FETCH_CONTENT_fft2d_GIT_TAG={FFT_TAG}",
                    f"-DOVERRIDABLE_FETCH_CONTENT_farmhash_GIT_REPOSITORY={FARMHASH_REPOSITORY}",
                    f"-DOVERRIDABLE_FETCH_CONTENT_farmhash_GIT_TAG={FARMHASH_TAG}",
                    "-DOVERRIDABLE_FETCH_CONTENT_USE_GIT=ON",
                ]
            )
            if cpuinfo_install_dir:
                options.append(
                    f"-Dcpuinfo_DIR:PATH={cpuinfo_install_dir / 'share' / 'cpuinfo'}"
                )
            if ruy_install_dir:
                options.append(
                    f"-Druy_DIR:PATH={ruy_install_dir / 'lib' / 'cmake' / 'ruy'}"
                )
            if absl_install_dir:
                options.append(
                    f"-Dabsl_DIR:PATH={absl_install_dir.joinpath('lib', 'cmake', 'absl')}"
                )
            if eigen_install_dir:
                options.append(
                    f"-DEigen3_DIR:PATH={eigen_install_dir.joinpath('share', 'eigen3', 'cmake')}"
                )
            if neon2sse_install_dir:
                options.append(
                    f"-DNEON_2_SSE_DIR:PATH={neon2sse_install_dir.joinpath('lib', 'cmake', 'NEON_2_SSE')}"
                )
            if flatbuffers_install_dir:
                options.append(
                    f"-DFlatBuffers_DIR:PATH={flatbuffers_install_dir.joinpath('lib', 'cmake', 'flatbuffers')}"
                )
            if gemmlowp_install_dir:
                options.append(
                    f"-Dgemmlowp_DIR:PATH={gemmlowp_install_dir.joinpath('lib', 'cmake', 'gemmlowp')}"
                )
            with self._api.context(cwd=self.src_dir):
                self._api.git.apply_patchfile(self._resource_func("tensorflow.patch"))
            return super()._build(
                "tensorflow",
                self.src_dir / "tensorflow" / "lite",
                target_triple,
                options,
                use_dest_dir=False,
            )
