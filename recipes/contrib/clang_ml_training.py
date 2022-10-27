# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for training ML inliner model for Clang."""

from google.protobuf import json_format as jsonpb

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipes.fuchsia.contrib.clang_ml_training import InputProperties

DEPS = [
    "fuchsia/build",
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/cipd_util",
    "fuchsia/docker",
    "fuchsia/git",
    "fuchsia/git_checkout",
    "fuchsia/jiri",
    "fuchsia/sso",
    "recipe_engine/buildbucket",
    "recipe_engine/cas",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/scheduler",
    "recipe_engine/step",
]

PROPERTIES = InputProperties

PLATFORM_TO_TARGET = {
    "linux-amd64": "x86_64-unknown-linux-gnu",
    "linux-arm64": "aarch64-unknown-linux-gnu",
    "mac-amd64": "x86_64-apple-darwin",
    "mac-arm64": "arm64-apple-darwin",
    "windows-amd64": "x86_64-pc-windows-msvc",
    "windows-arm64": "aarch64-pc-windows-msvc",
}

ML_COMPILER_OPT_TAG = "4120b973b3843a2b604533a40a0febcfba8e85ee"

REGISTRY_URL = "us-central1-docker.pkg.dev/fuchsia-artifacts/fuchsia-clang-mlgo"

IMAGE_NAME = "ml-compiler-opt"

CPUINFO_REPOSITORY = (
    "https://fuchsia.googlesource.com/third_party/github.com/pytorch/cpuinfo/"
)
CPUINFO_TAG = "e77879a708ba3cb7e6966a93fbbc0ec044300038"

RUY_REPOSITORY = "https://fuchsia.googlesource.com/third_party/github.com/google/ruy"
RUY_TAG = "3286a34cc8de6149ac6844107dfdffac91531e72"

ABSEIL_REPOSITORY = "https://fuchsia.googlesource.com/third_party/abseil-cpp"
ABSEIL_TAG = "273292d1cfc0a94a65082ee350509af1d113344d"

EIGEN_REPOSITORY = "https://third-party-mirror.googlesource.com/eigen"
EIGEN_TAG = "cefe4a0684b2d4165e775e1a4e8f0eaee8311cfe"

NEON_2_SSE_REPOSITORY = (
    "https://fuchsia.googlesource.com/third_party/github.com/intel/ARM_NEON_2_x86_SSE"
)
NEON_2_SSE_TAG = "a15b489e1222b2087007546b4912e21293ea86ff"

FLATBUFFERS_REPOSITORY = "https://fuchsia.googlesource.com/third_party/flatbuffers"
FLATBUFFERS_TAG = "615616cb5549a34bdf288c04bc1b94bd7a65c396"

PROTOBUF_REPOSITORY = "https://fuchsia.googlesource.com/third_party/protobuf"
PROTOBUF_TAG = "c9869dc7803eb0a21d7e589c40ff4f9288cd34ae"

# TODO: switch to our mirrors

TENSORFLOW_REPOSITORY = "https://github.com/tensorflow/tensorflow"
TENSORFLOW_TAG = "d74d591e8f9e42be640dd93cfa0584914e25e98e"

GEMMLOWP_REPOSITORY = "https://github.com/google/gemmlowp"
GEMMLOWP_TAG = "08e4bb339e34017a0835269d4a37c4ea04d15a69"

FFT_REPOSITORY = (
    "https://fuchsia.googlesource.com/third_party/github.com/petewarden/OouraFFT"
)
FFT_TAG = "c6fd2dd6d21397baa6653139d31d84540d5449a2"

FARMHASH_REPOSITORY = "https://github.com/google/farmhash"
FARMHASH_TAG = "0d859a811870d10f53a594927d0d0b97573ad06d"


def docker_run(api, pyscript, step_name=None, args=None, **kwargs):
    cmd = [
        "python",
        "/ml-compiler-opt/" + pyscript,
    ]
    if not args:
        args = []  # pragma: no cover
    cmd.extend(args)
    api.docker.run(
        step_name=step_name,
        image=REGISTRY_URL + "/" + IMAGE_NAME + ":" + ML_COMPILER_OPT_TAG,
        cmd_args=cmd,
        dir_mapping=[
            (api.path["start_dir"], api.path["start_dir"]),
            (
                api.path["start_dir"].join("vocab"),
                "/ml-compiler-opt/compiler_opt/rl/inlining/vocab",
            ),
        ],
        cwd="/ml-compiler-opt",
        env={"PYTHONPATH": "/ml-compiler-opt"},
        **kwargs,
    )


def RunSteps(api, props):
    props.step_iterations = props.step_iterations or 1000
    props.total_iterations = props.total_iterations or 5000
    vocab_dir = api.path["start_dir"].join("vocab")
    api.file.ensure_directory("ensure vocab directory", vocab_dir)

    if (
        props.clang_cas_digest
        and props.corpus_cas_digest
        and props.vocab_cas_digest
        and props.warmstart_cas_digest
    ):
        clang_dir = api.path["start_dir"].join("clang")
        api.cas.download("download clang", props.clang_cas_digest, clang_dir)
        corpus_dir = api.path["start_dir"].join("corpus")
        api.cas.download("download corpus", props.corpus_cas_digest, corpus_dir)
        api.cas.download("download vocab", props.vocab_cas_digest, vocab_dir)
        warmstart_dir = api.path["start_dir"].join("warmstart")
        api.cas.download(
            "download warmstart", props.warmstart_cas_digest, warmstart_dir
        )
    else:
        props.revision = props.revision or api.git.get_remote_branch_head(
            api.sso.sso_to_https(props.remote),
            "refs/heads/releases/canary",
        )
        # Incremental cache is not used, checkout.root_dir will be located
        # under api.path["start_dir"]
        checkout = api.checkout.fuchsia_with_options(
            build_input=build_pb2.Build.Input(
                gitiles_commit=common_pb2.GitilesCommit(
                    id=props.revision,
                    project=props.project,
                ),
            ),
            project=props.project,
            manifest=props.manifest,
            remote=props.remote,
        )

        with api.context(cwd=checkout.root_dir):
            project_data = api.jiri.project(["fuchsia"]).json.output
            assert len(project_data) == 1
            props.fuchsia_git_revision = project_data[0]["revision"]

            package_data = api.jiri.package(
                ["fuchsia/third_party/clang/${platform}"],
                test_data=[
                    {
                        "name": "fuchsia/third_party/clang/${platform}",
                        "manifest": str(
                            checkout.root_dir.join("integration", "prebuilts")
                        ),
                        "path": str(
                            checkout.root_dir.join(
                                "prebuilt", "third_party", "clang", "linux-x64"
                            )
                        ),
                        "platforms": [
                            "linux-amd64",
                            "linux-arm64",
                            "mac-amd64",
                            "windows-amd64",
                        ],
                        "version": "git_revision:f52666985d7011b539f26f54e09a5c89b62dad56",
                    }
                ],
            ).json.output
            assert len(package_data) == 1
            clang_version = package_data[0]["version"].split(":", 1)[1]

        with api.step.nest("prerequisites"):
            cipd_dir = api.path["start_dir"].join("cipd")
            pkgs = api.cipd.EnsureFile()
            pkgs.add_package("fuchsia/sdk/core/linux-amd64", "latest", "sdk")
            pkgs.add_package(
                "fuchsia/third_party/sysroot/linux",
                "vHxe_R1lXUJSZIw_71GEfm0b6DgPj6mr9zhFHucO2o0C",
                "linux",
            )
            pkgs.add_package(
                "fuchsia/third_party/cmake/${platform}",
                "integration",
            )
            pkgs.add_package(
                "fuchsia/third_party/ninja/${platform}",
                "integration",
            )
            api.cipd.ensure(cipd_dir, pkgs)
            sdk_dir = cipd_dir.join("sdk")
            sysroot_dir = cipd_dir.join("linux")

        # cpuinfo
        with api.step.nest("cpuinfo"):
            cpuinfo_src_dir, _ = api.git_checkout(
                CPUINFO_REPOSITORY,
                revision=CPUINFO_TAG,
            )
            cpuinfo_build_dir = api.path["start_dir"].join("cpuinfo_build")
            cpuinfo_install_dir = api.path["start_dir"].join("cpuinfo_install")
            api.step(
                "configure",
                [
                    cipd_dir.join("bin", "cmake"),
                    "-S",
                    cpuinfo_src_dir,
                    "-B",
                    cpuinfo_build_dir,
                    "-G",
                    "Ninja",
                    "-DCMAKE_MAKE_PROGRAM:PATH=%s" % cipd_dir.join("ninja"),
                    "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG:BOOL=ON",
                    "-DCMAKE_INSTALL_PREFIX:PATH=%s" % cpuinfo_install_dir,
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                    "-DCMAKE_TOOLCHAIN_FILE=%s"
                    % checkout.root_dir.join("scripts", "clang", "ToolChain.cmake"),
                    "-DCPUINFO_BUILD_UNIT_TESTS:BOOL=OFF",
                    "-DCPUINFO_BUILD_MOCK_TESTS:BOOL=OFF",
                    "-DCPUINFO_BUILD_BENCHMARKS:BOOL=OFF",
                ],
            )
            api.step(
                "build",
                [
                    cipd_dir.join("ninja"),
                    "-C",
                    cpuinfo_build_dir,
                    "install",
                ],
            )

        # ruy
        with api.step.nest("ruy"):
            ruy_src_dir, _ = api.git_checkout(
                RUY_REPOSITORY,
                revision=RUY_TAG,
            )
            ruy_build_dir = api.path["start_dir"].join("ruy_build")
            ruy_install_dir = api.path["start_dir"].join("ruy_install")
            api.step(
                "configure",
                [
                    cipd_dir.join("bin", "cmake"),
                    "-S",
                    ruy_src_dir,
                    "-B",
                    ruy_build_dir,
                    "-G",
                    "Ninja",
                    "-DCMAKE_MAKE_PROGRAM:PATH=%s" % cipd_dir.join("ninja"),
                    "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG:BOOL=ON",
                    "-DCMAKE_INSTALL_PREFIX:PATH=%s" % ruy_install_dir,
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                    "-DCMAKE_TOOLCHAIN_FILE=%s"
                    % checkout.root_dir.join("scripts", "clang", "ToolChain.cmake"),
                    "-Dcpuinfo_DIR:PATH=%s"
                    % cpuinfo_install_dir.join("share", "cpuinfo"),
                    "-DRUY_MINIMAL_BUILD:BOOL=ON",
                    "-DRUY_ENABLE_INSTALL:BOOL=ON",
                    "-DRUY_FIND_CPUINFO:BOOL=ON",
                ],
            )
            api.step(
                "build",
                [
                    cipd_dir.join("ninja"),
                    "-C",
                    ruy_build_dir,
                    "install",
                ],
            )

        # absl
        with api.step.nest("absl"):
            absl_src_dir, _ = api.git_checkout(
                ABSEIL_REPOSITORY,
                revision=ABSEIL_TAG,
            )
            absl_build_dir = api.path["start_dir"].join("absl_build")
            absl_install_dir = api.path["start_dir"].join("absl_install")
            api.step(
                "configure",
                [
                    cipd_dir.join("bin", "cmake"),
                    "-S",
                    absl_src_dir,
                    "-B",
                    absl_build_dir,
                    "-G",
                    "Ninja",
                    "-DCMAKE_MAKE_PROGRAM:PATH=%s" % cipd_dir.join("ninja"),
                    "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG:BOOL=ON",
                    "-DCMAKE_INSTALL_PREFIX:PATH=%s" % absl_install_dir,
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                    "-DCMAKE_TOOLCHAIN_FILE=%s"
                    % checkout.root_dir.join("scripts", "clang", "ToolChain.cmake"),
                    "-DABSL_BUILD_TESTING:BOOL=OFF",
                    "-DABSL_ENABLE_INSTALL:BOOL=ON",
                ],
            )
            api.step(
                "build",
                [
                    cipd_dir.join("ninja"),
                    "-C",
                    absl_build_dir,
                    "install",
                ],
            )

        # eigen
        with api.step.nest("eigen"):
            eigen_src_dir, _ = api.git_checkout(
                EIGEN_REPOSITORY,
                revision=EIGEN_TAG,
            )
            eigen_build_dir = api.path["start_dir"].join("eigen_build")
            eigen_install_dir = api.path["start_dir"].join("eigen_install")
            api.step(
                "configure",
                [
                    cipd_dir.join("bin", "cmake"),
                    "-S",
                    eigen_src_dir,
                    "-B",
                    eigen_build_dir,
                    "-G",
                    "Ninja",
                    "-DCMAKE_MAKE_PROGRAM:PATH=%s" % cipd_dir.join("ninja"),
                    "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG:BOOL=ON",
                    "-DCMAKE_INSTALL_PREFIX:PATH=%s" % eigen_install_dir,
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                    "-DCMAKE_TOOLCHAIN_FILE=%s"
                    % checkout.root_dir.join("scripts", "clang", "ToolChain.cmake"),
                    "-DEIGEN_BUILD_DOC:BOOL=OFF",
                    "-DEIGEN_BUILD_TESTING:BOOL=OFF",
                ],
            )
            api.step(
                "build",
                [
                    cipd_dir.join("ninja"),
                    "-C",
                    eigen_build_dir,
                    "install",
                ],
            )

        # ARM_NEON_2_x86_SSE
        with api.step.nest("neon2sse"):
            neon2sse_src_dir, _ = api.git_checkout(
                NEON_2_SSE_REPOSITORY,
                revision=NEON_2_SSE_TAG,
            )
            neon2sse_build_dir = api.path["start_dir"].join("neon2sse_build")
            neon2sse_install_dir = api.path["start_dir"].join("neon2sse_install")
            api.step(
                "configure",
                [
                    cipd_dir.join("bin", "cmake"),
                    "-S",
                    neon2sse_src_dir,
                    "-B",
                    neon2sse_build_dir,
                    "-G",
                    "Ninja",
                    "-DCMAKE_MAKE_PROGRAM:PATH=%s" % cipd_dir.join("ninja"),
                    "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG:BOOL=ON",
                    "-DCMAKE_INSTALL_PREFIX:PATH=%s" % neon2sse_install_dir,
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                    "-DCMAKE_TOOLCHAIN_FILE=%s"
                    % checkout.root_dir.join("scripts", "clang", "ToolChain.cmake"),
                ],
            )
            api.step(
                "build",
                [
                    cipd_dir.join("ninja"),
                    "-C",
                    neon2sse_build_dir,
                    "install",
                ],
            )

        # flatbuffers
        with api.step.nest("flatbuffers"):
            flatbuffers_src_dir, _ = api.git_checkout(
                FLATBUFFERS_REPOSITORY,
                revision=FLATBUFFERS_TAG,
            )
            flatbuffers_build_dir = api.path["start_dir"].join("flatbuffers_build")
            flatbuffers_install_dir = api.path["start_dir"].join("flatbuffers_install")
            api.step(
                "configure",
                [
                    cipd_dir.join("bin", "cmake"),
                    "-S",
                    flatbuffers_src_dir,
                    "-B",
                    flatbuffers_build_dir,
                    "-G",
                    "Ninja",
                    "-DCMAKE_MAKE_PROGRAM:PATH=%s" % cipd_dir.join("ninja"),
                    "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG:BOOL=ON",
                    "-DCMAKE_INSTALL_PREFIX:PATH=%s" % flatbuffers_install_dir,
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                    "-DCMAKE_TOOLCHAIN_FILE=%s"
                    % checkout.root_dir.join("scripts", "clang", "ToolChain.cmake"),
                    "-DFLATBUFFERS_BUILD_TESTS:BOOL=OFF",
                ],
            )
            api.step(
                "build",
                [
                    cipd_dir.join("ninja"),
                    "-C",
                    flatbuffers_build_dir,
                    "install",
                ],
            )

        # tensorflow
        with api.step.nest("tensorflow"):
            # TODO: extend tensorflow to allow using our own checkouts
            # gemmlowp_src_dir, _ = api.git_checkout(
            #     GEMMLOWP_REPOSITORY,
            #     revision=GEMMLOWP_TAG,
            # )
            # fft_src_dir, _ = api.git_checkout(
            #     FFT_REPOSITORY,
            #     revision=FFT_TAG,
            # )
            # farmhash_src_dir, _ = api.git_checkout(
            #     FARMHASH_REPOSITORY,
            #     revision=FARMHASH_TAG,
            # )

            tensorflow_src_dir, _ = api.git_checkout(
                TENSORFLOW_REPOSITORY,
                revision=TENSORFLOW_TAG,
            )
            tensorflow_build_dir = api.path["start_dir"].join("tensorflow_build")
            tensorflow_install_dir = api.path["start_dir"].join("tensorflow_install")
            api.step(
                "configure",
                [
                    cipd_dir.join("bin", "cmake"),
                    "-S",
                    tensorflow_src_dir.join("tensorflow", "lite"),
                    "-B",
                    tensorflow_build_dir,
                    "-G",
                    "Ninja",
                    "-DCMAKE_MAKE_PROGRAM:PATH=%s" % cipd_dir.join("ninja"),
                    "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG:BOOL=ON",
                    "-DCMAKE_INSTALL_PREFIX:PATH=%s" % tensorflow_install_dir,
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                    "-DCMAKE_TOOLCHAIN_FILE=%s"
                    % checkout.root_dir.join("scripts", "clang", "ToolChain.cmake"),
                    "-DTFLITE_ENABLE_INSTALL:BOOL=ON",
                    "-DTFLITE_ENABLE_XNNPACK:BOOL=OFF",
                    "-Dcpuinfo_DIR:PATH=%s"
                    % cpuinfo_install_dir.join("share", "cpuinfo"),
                    "-Druy_DIR:PATH=%s" % ruy_install_dir.join("lib", "cmake", "ruy"),
                    "-Dabsl_DIR:PATH=%s"
                    % absl_install_dir.join("lib", "cmake", "absl"),
                    "-DEigen3_DIR:PATH=%s"
                    % eigen_install_dir.join("share", "eigen3", "cmake"),
                    "-DNEON_2_SSE_DIR:PATH=%s"
                    % neon2sse_install_dir.join("lib", "cmake", "NEON_2_SSE"),
                    "-DFlatbuffers_DIR:PATH=%s"
                    % flatbuffers_install_dir.join("lib", "cmake", "flatbuffers"),
                    "-DOVERRIDABLE_FETCH_CONTENT_fft2d_GIT_REPOSITORY=%s"
                    % FFT_REPOSITORY,
                    "-DOVERRIDABLE_FETCH_CONTENT_fft2d_GIT_TAG=%s" % FFT_TAG,
                    "-DOVERRIDABLE_FETCH_CONTENT_farmhash_GIT_REPOSITORY=%s"
                    % FARMHASH_REPOSITORY,
                    "-DOVERRIDABLE_FETCH_CONTENT_farmhash_GIT_TAG=%s" % FARMHASH_TAG,
                    "-DOVERRIDABLE_FETCH_CONTENT_USE_GIT=ON",
                ],
            )
            api.step(
                "build",
                [
                    cipd_dir.join("ninja"),
                    "-C",
                    tensorflow_build_dir,
                    "install",
                ],
            )

        # protobuf
        with api.step.nest("protobuf"):
            protobuf_src_dir, _ = api.git_checkout(
                PROTOBUF_REPOSITORY,
                revision=PROTOBUF_TAG,
            )
            protobuf_build_dir = api.path["start_dir"].join("protobuf_build")
            protobuf_install_dir = api.path["start_dir"].join("protobuf_install")
            api.step(
                "configure",
                [
                    cipd_dir.join("bin", "cmake"),
                    "-S",
                    protobuf_src_dir.join("cmake"),
                    "-B",
                    protobuf_build_dir,
                    "-G",
                    "Ninja",
                    "-DCMAKE_MAKE_PROGRAM:PATH=%s" % cipd_dir.join("ninja"),
                    "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG:BOOL=ON",
                    "-DCMAKE_INSTALL_PREFIX:PATH=%s" % protobuf_install_dir,
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                    "-DCMAKE_TOOLCHAIN_FILE=%s"
                    % checkout.root_dir.join("scripts", "clang", "ToolChain.cmake"),
                    "-Dprotobuf_BUILD_TESTS:BOOL=OFF",
                ],
            )
            api.step(
                "build",
                [
                    cipd_dir.join("ninja"),
                    "-C",
                    protobuf_build_dir,
                    "install",
                ],
            )

        # llvm
        with api.step.nest("llvm"):
            llvm_src_dir, _ = api.git_checkout(
                "https://llvm.googlesource.com/llvm-project",
                revision=clang_version,
            )
            llvm_build_dir = api.path["start_dir"].join("llvm_build")
            api.step(
                "configure",
                [
                    cipd_dir.join("bin", "cmake"),
                    "-S",
                    llvm_src_dir.join("llvm"),
                    "-B",
                    llvm_build_dir,
                    "-G",
                    "Ninja",
                    "-DCMAKE_MAKE_PROGRAM=%s" % cipd_dir.join("ninja"),
                    "-DCMAKE_INSTALL_PREFIX=",
                    "-DLLVM_ENABLE_LTO=OFF",
                    "-DCMAKE_TOOLCHAIN_FILE=%s"
                    % checkout.root_dir.join("scripts", "clang", "ToolChain.cmake"),
                    "-DLINUX_x86_64-unknown-linux-gnu_SYSROOT=%s" % sysroot_dir,
                    "-DLINUX_aarch64-unknown-linux-gnu_SYSROOT=%s" % sysroot_dir,
                    "-DFUCHSIA_SDK=%s" % cipd_dir.join("sdk"),
                    "-Dcpuinfo_DIR:PATH=%s"
                    % cpuinfo_install_dir.join("share", "cpuinfo"),
                    "-Druy_DIR:PATH=%s" % ruy_install_dir.join("lib", "cmake", "ruy"),
                    "-Dabsl_DIR:PATH=%s"
                    % absl_install_dir.join("lib", "cmake", "absl"),
                    "-DEigen3_DIR:PATH=%s"
                    % eigen_install_dir.join("share", "eigen3", "cmake"),
                    "-DNEON_2_SSE_DIR:PATH=%s"
                    % neon2sse_install_dir.join("lib", "cmake", "NEON_2_SSE"),
                    "-DFlatbuffers_DIR:PATH=%s"
                    % flatbuffers_install_dir.join("lib", "cmake", "flatbuffers"),
                    "-Dprotobuf_DIR:PATH=%s"
                    % protobuf_install_dir.join("lib", "cmake", "protobuf"),
                    "-Dtensorflow-lite_DIR:PATH=%s"
                    % tensorflow_install_dir.join("lib", "cmake", "tensorflow-lite"),
                    "-DTENSORFLOW_SRC_DIR:PATH=%s" % tensorflow_src_dir,
                    "-DLLVM_HAVE_TFLITE:BOOL=ON",
                    "-C",
                    llvm_src_dir.join(
                        "clang",
                        "cmake",
                        "caches",
                        "Fuchsia-stage2.cmake",
                    ),
                ],
            )

            # Build the Clang distribution.
            api.step(
                "build",
                [
                    cipd_dir.join("ninja"),
                    "-C",
                    llvm_build_dir,
                    "distribution",
                ],
            )

            # Create the Clang toolchain.
            clang_dir = api.path["start_dir"].join("clang")
            with api.context(env={"DESTDIR": clang_dir}):
                api.step(
                    "install",
                    [
                        cipd_dir.join("ninja"),
                        "-C",
                        llvm_build_dir,
                        "install-distribution",
                    ],
                )
            api.step(
                "generate runtimes.json",
                cmd=[
                    "vpython3",
                    checkout.root_dir.join("scripts", "clang", "generate_runtimes.py"),
                    "--clang-prefix=%s" % clang_dir,
                    "--sdk-dir=%s" % sdk_dir,
                    "--build-id-dir=%s" % clang_dir.join("lib", ".build-id"),
                ],
                stdout=api.raw_io.output_text(
                    leak_to=clang_dir.join("lib", "runtime.json"), add_output_log=True
                ),
            )

            # Upload the Clang binaries to CAS.
            props.clang_cas_digest = api.cas.archive("archive clang", clang_dir)

            # Use the just built Clang toolchain to build Fuchsia.
            api.build.clang_toolchain_dir = clang_dir

        with api.step.nest("corpus"):
            corpus_dir = api.path["start_dir"].join("corpus")

            for target_arch, fint_params_path in props.fint_params_paths.items():
                with api.step.nest(target_arch):
                    fint_params = api.file.read_text(
                        "read fint params",
                        checkout.root_dir.join(fint_params_path),
                        test_data='field: "value"',
                    )
                    fint_params += "include_default_ninja_target: true\n"
                    fint_params += 'gn_args: "clang_embed_bitcode = true"\n'
                    fint_params += 'gn_args: "clang_ml_inliner = false"\n'
                    api.file.write_text(
                        "write fint params",
                        checkout.root_dir.join(fint_params_path),
                        fint_params,
                    )

                    # Build Fuchsia for each target architecture...
                    build_result = api.build.with_options(
                        checkout=checkout,
                        fint_params_path=fint_params_path,
                        build_dir=checkout.root_dir.join("out", target_arch),
                        clean_check=False,
                    )

                    with api.step.nest("check binary sizes") as presentation:
                        presentation.logs["binary sizes JSON output"] = api.json.dumps(
                            build_result.binary_sizes, indent=2
                        )

                    # ...and extract IR from the generated object files.
                    docker_run(
                        api,
                        pyscript="compiler_opt/tools/extract_ir.py",
                        step_name="extract ir",
                        args=[
                            "--cmd_filter=^-O2|-Os|-Oz$",
                            "--input=%s" % build_result.compdb_path,
                            "--input_type=json",
                            "--llvm_objcopy_path=%s"
                            % build_result.tool("llvm-objcopy"),
                            "--output_dir=%s" % corpus_dir.join(target_arch),
                        ],
                    )

            # Combine IR from both builds into a single training corpus.
            docker_run(
                api,
                pyscript="compiler_opt/tools/combine_training_corpus.py",
                step_name="combine training corpus",
                args=[
                    "--root_dir=%s" % corpus_dir,
                ],
            )
            # Upload the corpus to CAS.
            props.corpus_cas_digest = api.cas.archive("archive corpus", corpus_dir)

        with api.step.nest("train"):
            default_trace_dir = api.path["start_dir"].join("default_trace")

            docker_run(
                api,
                pyscript="compiler_opt/tools/generate_default_trace.py",
                step_name="generate default trace",
                args=[
                    "--data_path=%s" % corpus_dir,
                    "--output_path=%s" % default_trace_dir,
                    "--gin_files=%s"
                    % "/ml-compiler-opt/compiler_opt/rl/inlining/gin_configs/common.gin",
                    "--gin_bindings=clang_path='%s'" % clang_dir.join("bin", "clang"),
                    "--gin_bindings=llvm_size_path='%s'"
                    % clang_dir.join("bin", "llvm-size"),
                    "--sampling_rate=0.2",
                ],
            )

            api.cas.archive("archive default trace", default_trace_dir)

            docker_run(
                api,
                pyscript="compiler_opt/tools/sparse_bucket_generator.py",
                step_name="generate default vocab",
                args=[
                    "--gin_files=%s"
                    % "/ml-compiler-opt/compiler_opt/rl/inlining/gin_configs/common.gin",
                    "--input=%s" % default_trace_dir,
                    "--output_dir=%s" % vocab_dir,
                ],
            )

            props.vocab_cas_digest = api.cas.archive("archive default vocab", vocab_dir)

            warmstart_dir = api.path["start_dir"].join("warmstart")

            # Train a behavioral cloning model based on the above trace, that mimics
            # default inlining behavior. This is the 'warmstart' model.
            docker_run(
                api,
                pyscript="compiler_opt/rl/train_bc.py",
                step_name="train bc",
                args=[
                    "--root_dir=%s" % warmstart_dir,
                    "--data_path=%s" % default_trace_dir,
                    "--gin_files=%s"
                    % "/ml-compiler-opt/compiler_opt/rl/inlining/gin_configs/behavioral_cloning_nn_agent.gin",
                ],
            )

            # Upload the warmstart model to CAS.
            props.warmstart_cas_digest = api.cas.archive(
                "archive warmstart", warmstart_dir
            )

            api.scheduler.emit_trigger(
                api.scheduler.BuildbucketTrigger(
                    properties=jsonpb.MessageToDict(
                        props, preserving_proto_field_name=True
                    ),
                ),
                project=api.buildbucket.build.builder.project,
                jobs=[
                    "prod-clang-ml-training"
                    if api.buildbucket.builder_id.bucket == "prod"
                    else "toolchain.ci-clang-ml-training"
                ],
            )

            return

    model_dir = api.path["start_dir"].join("model")
    if props.model_cas_digest:
        api.cas.download("download model", props.model_cas_digest, model_dir)

    if props.iterations < props.total_iterations:
        with api.step.nest("train"), api.context(
            env={"TF_CPP_MIN_LOG_LEVEL": 2},
        ):
            props.iterations += props.step_iterations

            # Starting from the 'warmstart' model, train the optimized model.
            docker_run(
                api,
                pyscript="compiler_opt/rl/train_locally.py",
                step_name="train locally",
                args=[
                    "--root_dir=%s" % model_dir,
                    "--data_path=%s" % corpus_dir,
                    "--gin_bindings=clang_path='%s'" % clang_dir.join("bin", "clang"),
                    "--gin_bindings=llvm_size_path='%s'"
                    % clang_dir.join("bin", "llvm-size"),
                    "--num_modules=100",
                    "--gin_files=%s"
                    % "/ml-compiler-opt/compiler_opt/rl/inlining/gin_configs/ppo_nn_agent.gin",
                    "--gin_bindings=train_eval.warmstart_policy_dir='%s'"
                    % warmstart_dir.join("saved_policy"),
                    "--gin_bindings=train_eval.num_policy_iterations=%d"
                    % props.iterations,
                    # TODO(phosek): Re-enable this once the issue we've seen on bots is addressed.
                    "--gin_bindings=train_eval.use_random_network_distillation=False",
                ],
            )

            # Upload the model into CAS...
            props.model_cas_digest = api.cas.archive("archive model", model_dir)

            api.scheduler.emit_trigger(
                api.scheduler.BuildbucketTrigger(
                    properties=jsonpb.MessageToDict(
                        props, preserving_proto_field_name=True
                    ),
                ),
                project=api.buildbucket.build.builder.project,
                jobs=[
                    "prod-clang-ml-training"
                    if api.buildbucket.builder_id.bucket == "prod"
                    else "toolchain.ci-clang-ml-training"
                ],
            )
            return

    if api.buildbucket.builder_id.bucket == "prod":
        saved_policy_dir = model_dir.join("saved_policy")
        api.cipd_util.upload_package(
            "fuchsia/model/inlining",
            saved_policy_dir,
            search_tag={"git_revision": props.fuchsia_git_revision},
        )

    venv_dir = api.path["start_dir"].join("tensorflow-venv")
    tensorflow_aot_path = api.step(
        "get tensorflow",
        cmd=[
            "python",
            api.resource("get_tensorflow.py"),
            "-vpython-root",
            venv_dir,
        ],
        stdout=api.raw_io.output_text(name="tensorflow-path", add_output_log=True),
        step_test_data=lambda: api.raw_io.test_api.stream_output_text(
            "%s" % venv_dir.join("lib", "python3.8", "site-packages", "tensorflow")
        ),
    ).stdout.strip()
    tensorflow_aot_compiler = tensorflow_aot_path + "/../../../../bin/saved_model_cli"

    # TODO(phosek): We would ideally read the targets from Jiri manifest as:
    # for platform in package_data[0]["platforms"]:
    #     if not platform in PLATFORM_TO_TARGET:
    #         continue
    with api.step.nest("generate"):
        for platform in sorted(PLATFORM_TO_TARGET.keys()):
            with api.step.nest(platform):
                inliner_model_dir = api.path["start_dir"].join(
                    "inliner_model", platform
                )
                api.step(
                    "aot compile model",
                    [
                        tensorflow_aot_compiler,
                        "aot_compile_cpu",
                        "--multithreading=false",
                        "--dir=%s" % model_dir.join("saved_policy"),
                        "--tag_set=serve",
                        "--signature_def_key=action",
                        "--output_prefix=%s"
                        % inliner_model_dir.join("InlinerSizeModel"),
                        "--cpp_class=llvm::InlinerSizeModel",
                        "--target_triple=%s" % PLATFORM_TO_TARGET[platform],
                    ],
                )

                tensorflow_aot_dir = api.path.abs_to_path(tensorflow_aot_path)
                api.file.copytree(
                    "copy tensorflow headers",
                    tensorflow_aot_dir.join("include"),
                    inliner_model_dir.join("tensorflow", "include"),
                )
                api.file.copytree(
                    "copy xla_aot_runtime_src",
                    tensorflow_aot_dir.join("xla_aot_runtime_src"),
                    inliner_model_dir.join("tensorflow", "xla_aot_runtime_src"),
                )

                api.cas.archive("archive aot model", inliner_model_dir)

                if api.buildbucket.builder_id.bucket == "prod":
                    api.cipd_util.upload_package(
                        "fuchsia/model/inlining/%s" % platform,
                        inliner_model_dir,
                        search_tag={"git_revision": props.fuchsia_git_revision},
                    )

    with api.step.nest("evaluate"):
        # Evaluate trained policy on a corpus.
        with api.context(
            env={"TF_CPP_MIN_LOG_LEVEL": 2},
        ):
            output_dir = api.path["start_dir"].join("performance")
            report_path = output_dir.join("performance_report")
            docker_run(
                api,
                pyscript="compiler_opt/tools/generate_default_trace.py",
                step_name="evalucate trained policy",
                args=[
                    "--data_path=%s" % corpus_dir,
                    "--policy_path=%s" % model_dir.join("saved_policy"),
                    "--output_performance_path=%s" % report_path,
                    "--gin_files=%s"
                    % "/ml-compiler-opt/compiler_opt/rl/inlining/gin_configs/common.gin",
                    "--gin_bindings=clang_path='%s'" % clang_dir.join("bin", "clang"),
                    "--gin_bindings=llvm_size_path='%s'"
                    % clang_dir.join("bin", "llvm-size"),
                    "--sampling_rate=0.2",
                ],
            )
            api.cas.archive("archive performance report", output_dir)

        # Evaluate trained policy on Fuchsia.

        # TODO(phosek): This logic is largely the same as the one during the corpus
        # extraction, we should deduplicate it by extracting the code into a subroutine.
        checkout = api.checkout.fuchsia_with_options(
            build_input=build_pb2.Build.Input(
                gitiles_commit=common_pb2.GitilesCommit(
                    id=props.revision,
                    project=props.project,
                ),
            ),
            project=props.project,
            manifest=props.manifest,
            remote=props.remote,
        )

        with api.context(cwd=checkout.root_dir):
            project_data = api.jiri.project(["fuchsia"]).json.output
            assert len(project_data) == 1
            props.fuchsia_git_revision = project_data[0]["revision"]

            package_data = api.jiri.package(
                ["fuchsia/third_party/clang/${platform}"],
                test_data=[
                    {
                        "name": "fuchsia/third_party/clang/${platform}",
                        "manifest": str(
                            checkout.root_dir.join("integration", "prebuilts")
                        ),
                        "path": str(
                            checkout.root_dir.join(
                                "prebuilt", "third_party", "clang", "linux-x64"
                            )
                        ),
                        "platforms": [
                            "linux-amd64",
                            "linux-arm64",
                            "mac-amd64",
                            "windows-amd64",
                        ],
                        "version": "git_revision:f52666985d7011b539f26f54e09a5c89b62dad56",
                    }
                ],
            ).json.output
            assert len(package_data) == 1
            clang_version = package_data[0]["version"].split(":", 1)[1]

        with api.step.nest("llvm"):
            llvm_project_dir, _ = api.git_checkout(
                "https://llvm.googlesource.com/llvm-project",
                revision=clang_version,
            )

            cipd_dir = api.path["start_dir"].join("cipd")
            pkgs = api.cipd.EnsureFile()
            pkgs.add_package("fuchsia/sdk/core/linux-amd64", "latest", "sdk")
            pkgs.add_package(
                "fuchsia/third_party/sysroot/linux",
                "cRfnTYaepVtGDfQL7T9Y-ma4NvFkOY_8Sxs16dzh4_UC",
                "linux",
            )
            pkgs.add_package(
                "fuchsia/third_party/cmake/${platform}",
                "integration",
            )
            pkgs.add_package(
                "fuchsia/third_party/ninja/${platform}",
                "integration",
            )
            api.cipd.ensure(cipd_dir, pkgs)
            sdk_dir = cipd_dir.join("sdk")
            sysroot_dir = cipd_dir.join("linux")

            inliner_model_dir = api.path["start_dir"].join(
                "inliner_model", "linux-amd64"
            )

            # Run CMake to configure Clang build.
            build_dir = api.path["start_dir"].join("llvm_build")
            api.step(
                "configure",
                [
                    cipd_dir.join("bin", "cmake"),
                    "-G",
                    "Ninja",
                    "-DCMAKE_MAKE_PROGRAM=%s" % cipd_dir.join("ninja"),
                    "-DCMAKE_INSTALL_PREFIX=",
                    "-DLLVM_ENABLE_LTO=OFF",
                    "-DCMAKE_TOOLCHAIN_FILE=%s"
                    % checkout.root_dir.join("scripts", "clang", "ToolChain.cmake"),
                    "-DLINUX_x86_64-unknown-linux-gnu_SYSROOT=%s" % sysroot_dir,
                    "-DLINUX_aarch64-unknown-linux-gnu_SYSROOT=%s" % sysroot_dir,
                    "-DFUCHSIA_SDK=%s" % cipd_dir.join("sdk"),
                    "-DTENSORFLOW_AOT_PATH=%s" % inliner_model_dir.join("tensorflow"),
                    "-DLLVM_OVERRIDE_MODEL_HEADER_INLINERSIZEMODEL=%s"
                    % inliner_model_dir.join("InlinerSizeModel.h"),
                    "-DLLVM_OVERRIDE_MODEL_OBJECT_INLINERSIZEMODEL=%s"
                    % inliner_model_dir.join("InlinerSizeModel.o"),
                    "-DLLVM_RAEVICT_MODEL_PATH=none",
                    "-DCMAKE_INSTALL_RPATH_USE_LINK_PATH=ON",
                    "-DCMAKE_SYSROOT=%s" % sysroot_dir,
                    "-C",
                    llvm_project_dir.join(
                        "clang",
                        "cmake",
                        "caches",
                        "Fuchsia-stage2.cmake",
                    ),
                    "-S",
                    llvm_project_dir.join("llvm"),
                    "-B",
                    build_dir,
                ],
            )

            # Build the Clang distribution.
            api.step(
                "build",
                [
                    cipd_dir.join("ninja"),
                    "-C",
                    build_dir,
                    "distribution",
                ],
            )

            # Create the Clang toolchain.
            clang_dir = api.path["start_dir"].join("clang")
            with api.context(env={"DESTDIR": clang_dir}):
                api.step(
                    "install",
                    [
                        cipd_dir.join("ninja"),
                        "-C",
                        build_dir,
                        "install-distribution",
                    ],
                )
            api.step(
                "generate runtimes.json",
                cmd=[
                    "vpython3",
                    "-vpython-spec",
                    api.resource("tensorflow.vpython"),
                    checkout.root_dir.join("scripts", "clang", "generate_runtimes.py"),
                    "--clang-prefix=%s" % clang_dir,
                    "--sdk-dir=%s" % sdk_dir,
                    "--build-id-dir=%s" % clang_dir.join("lib", ".build-id"),
                ],
                stdout=api.raw_io.output_text(
                    leak_to=clang_dir.join("lib", "runtime.json"), add_output_log=True
                ),
            )

            # Use the just built Clang toolchain to build Fuchsia.
            api.build.clang_toolchain_dir = clang_dir

            # Upload the Clang binaries to CAS.
            api.cas.archive("archive clang", clang_dir)

        with api.step.nest("fuchsia"):
            corpus_dir = api.path["start_dir"].join("corpus")

            for target_arch, fint_params_path in props.fint_params_paths.items():
                with api.step.nest(target_arch):
                    # Build Fuchsia for each target architecture...
                    build_result = api.build.with_options(
                        checkout=checkout,
                        fint_params_path=fint_params_path,
                        build_dir=checkout.root_dir.join("out", target_arch),
                        clean_check=False,
                    )

                    with api.step.nest("check binary sizes") as presentation:
                        presentation.logs["binary sizes JSON output"] = api.json.dumps(
                            build_result.binary_sizes, indent=2
                        )


def GenTests(api):
    yield (
        api.buildbucket_util.test("bootstrap", bucket="prod")
        + api.properties(
            manifest="fuchsia",
            remote="https://fuchsia.googlesource.com/fuchsia",
            fint_params_paths={
                "arm64": "specs/clang-ml-training-arm64.fint.textproto",
                "x64": "specs/clang-ml-training-x64.fint.textproto",
            },
        )
    )

    yield (
        api.buildbucket_util.test("first", bucket="prod")
        + api.properties(
            manifest="fuchsia",
            remote="https://fuchsia.googlesource.com/fuchsia",
            fint_params_paths={
                "arm64": "specs/clang-ml-training-arm64.fint.textproto",
                "x64": "specs/clang-ml-training-x64.fint.textproto",
            },
            fuchsia_git_revision="a" * 40,
            clang_cas_digest="e753d52dc007dca2c5cc6db29fa8e261bb62003a962c222e74c6a092926fc368/4750",
            corpus_cas_digest="e753d52dc007dca2c5cc6db29fa8e261bb62003a962c222e74c6a092926fc368/4750",
            vocab_cas_digest="e753d52dc007dca2c5cc6db29fa8e261bb62003a962c222e74c6a092926fc368/4750",
            warmstart_cas_digest="e753d52dc007dca2c5cc6db29fa8e261bb62003a962c222e74c6a092926fc368/4750",
            step_iterations=100,
            total_iterations=300,
        )
    )

    yield (
        api.buildbucket_util.test("last", bucket="prod")
        + api.properties(
            manifest="fuchsia",
            remote="https://fuchsia.googlesource.com/fuchsia",
            fint_params_paths={
                "arm64": "fint_params/clang-ml-training-arm64.textproto",
                "x64": "fint_params/clang-ml-training-x64.textproto",
            },
            fuchsia_git_revision="a" * 40,
            clang_cas_digest="e753d52dc007dca2c5cc6db29fa8e261bb62003a962c222e74c6a092926fc368/4750",
            corpus_cas_digest="e753d52dc007dca2c5cc6db29fa8e261bb62003a962c222e74c6a092926fc368/4750",
            vocab_cas_digest="e753d52dc007dca2c5cc6db29fa8e261bb62003a962c222e74c6a092926fc368/4750",
            warmstart_cas_digest="e753d52dc007dca2c5cc6db29fa8e261bb62003a962c222e74c6a092926fc368/4750",
            model_cas_digest="e753d52dc007dca2c5cc6db29fa8e261bb62003a962c222e74c6a092926fc368/4750",
            iterations=200,
            step_iterations=100,
            total_iterations=300,
        )
    )

    yield (
        api.buildbucket_util.test("generate", bucket="prod")
        + api.properties(
            manifest="fuchsia",
            remote="https://fuchsia.googlesource.com/fuchsia",
            fint_params_paths={
                "arm64": "fint_params/clang-ml-training-arm64.textproto",
                "x64": "fint_params/clang-ml-training-x64.textproto",
            },
            fuchsia_git_revision="a" * 40,
            clang_cas_digest="e753d52dc007dca2c5cc6db29fa8e261bb62003a962c222e74c6a092926fc368/4750",
            corpus_cas_digest="e753d52dc007dca2c5cc6db29fa8e261bb62003a962c222e74c6a092926fc368/4750",
            vocab_cas_digest="e753d52dc007dca2c5cc6db29fa8e261bb62003a962c222e74c6a092926fc368/4750",
            warmstart_cas_digest="e753d52dc007dca2c5cc6db29fa8e261bb62003a962c222e74c6a092926fc368/4750",
            model_cas_digest="e753d52dc007dca2c5cc6db29fa8e261bb62003a962c222e74c6a092926fc368/4750",
            iterations=300,
            step_iterations=100,
            total_iterations=300,
        )
    )
