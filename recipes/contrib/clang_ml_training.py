# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for training ML inliner model for Clang."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.recipes.fuchsia.contrib.clang_ml_training import InputProperties, TrainingMode

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    checkout as checkout_module,
    cipd_util as cipd_util_module,
    cmake as cmake_module,
    docker as docker_module,
    git as git_module,
    git_checkout as git_checkout_module,
    jiri as jiri_module,
    ninja as ninja_module,
    platform_util as platform_util_module,
    raw_result as raw_result_module,
    sso as sso_module,
    toolchain as toolchain_module,
    toolchain_3p_libs as toolchain_3p_libs_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    json as json_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    build: build_module.API
    buildbucket: buildbucket_module.API
    cas_util: cas_util_module.API
    checkout: checkout_module.API
    cipd: cipd_module.API
    cipd_util: cipd_util_module.API
    cmake: cmake_module.API
    context: context_module.API
    docker: docker_module.API
    file: file_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    jiri: jiri_module.API
    json: json_module.API
    ninja: ninja_module.API
    path: path_module.API
    platform: platform_module.API
    platform_util: platform_util_module.API
    raw_io: raw_io_module.API
    raw_result: raw_result_module.API
    sso: sso_module.API
    step: step_module.API
    toolchain: toolchain_module.API
    toolchain_3p_libs: toolchain_3p_libs_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

PLATFORM_TO_TARGET = {
    "linux-amd64": "x86_64-unknown-linux-gnu",
    "linux-arm64": "aarch64-unknown-linux-gnu",
    "mac-amd64": "x86_64-apple-darwin",
    "mac-arm64": "arm64-apple-darwin",
    "windows-amd64": "x86_64-pc-windows-msvc",
    "windows-arm64": "aarch64-pc-windows-msvc",
}

ML_COMPILER_OPT_TAG = "c00eebcc23f503f4fb875d0d3e3bdb42d3d1ff1c"

REGISTRY_URL = "us-central1-docker.pkg.dev/fuchsia-artifacts/fuchsia-clang-mlgo"

IMAGE_NAME = "ml-compiler-opt"

# TODO: switch to our mirrors


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    props.revision = props.revision or api.git.get_remote_branch_head(
        api.sso.sso_to_https(props.remote),
        "refs/heads/releases/canary",
    )
    # Incremental cache is not used, checkout.root_dir will be located
    # under api.path.start_dir
    checkout = api.checkout.fuchsia_with_options(
        build_input=build_pb2.Build.Input(
            gitiles_commit=common_pb2.GitilesCommit(
                id=props.revision,
                project=props.project,
                host=urlparse(api.sso.sso_to_https(props.remote)).hostname,
            ),
        ),
        project=props.project,
        manifest=props.manifest,
        remote=props.remote,
    )
    ninja_jobs = api.platform.cpu_count

    with api.context(cwd=checkout.root_dir):
        revision = checkout.project("fuchsia")["revision"]

        package_data = api.jiri.package(
            ["fuchsia/third_party/clang/${platform}"],
            test_data=[
                {
                    "name": "fuchsia/third_party/clang/${platform}",
                    "manifest": str(
                        checkout.root_dir.joinpath("integration", "prebuilts")
                    ),
                    "path": str(
                        checkout.root_dir.joinpath(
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
        )
        assert len(package_data) == 1
        clang_version = package_data[0]["version"].split(":", 1)[1]
        if props.clang_revision:
            clang_version = props.clang_revision

    with api.step.nest("prerequisites"):
        cipd_dir = api.path.start_dir / "cipd"
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("fuchsia/sdk/core/linux-amd64", "latest", "sdk")
        pkgs.add_package(
            "fuchsia/third_party/sysroot/linux",
            "integration",
            "linux",
        )
        pkgs.add_package(
            "fuchsia/third_party/cmake/${platform}",
            "git_revision:7a989a581c8da2fe9822096ee00b288c376b6117",
        )
        pkgs.add_package(
            "fuchsia/third_party/ninja/${platform}",
            "integration",
        )
        api.cipd.ensure(cipd_dir, pkgs)
        sdk_dir = cipd_dir / "sdk"
        sysroot_dir = cipd_dir / "linux"

    with api.step.nest("mlgo dependencies"):
        host_dep_libs = api.toolchain_3p_libs(
            toolchain_dir=checkout.root_dir
            / "prebuilt"
            / "third_party"
            / "clang"
            / "linux-x64",
            sysroot_dir=sysroot_dir,
        )
        host_platform = api.platform_util.host
        host_triple = host_platform.triple

        cpuinfo_install_dir = host_dep_libs.cpuinfo.build(host_triple)
        ruy_install_dir = host_dep_libs.ruy.build(
            host_triple, cpuinfo_install_dir=cpuinfo_install_dir
        )
        absl_install_dir = host_dep_libs.absl.build(host_triple)
        eigen_install_dir = host_dep_libs.eigen.build(host_triple)
        neon2sse_install_dir = host_dep_libs.neon2sse.build(host_triple)
        flatbuffers_install_dir = host_dep_libs.flatbuffers.build(host_triple)
        gemmlowp_install_dir = host_dep_libs.gemmlowp.build(host_triple)
        tensorflow_install_dir = host_dep_libs.tensorflow.build(
            host_triple,
            cpuinfo_install_dir=cpuinfo_install_dir,
            ruy_install_dir=ruy_install_dir,
            absl_install_dir=absl_install_dir,
            eigen_install_dir=eigen_install_dir,
            neon2sse_install_dir=neon2sse_install_dir,
            flatbuffers_install_dir=flatbuffers_install_dir,
            gemmlowp_install_dir=gemmlowp_install_dir,
        )
        zstd_install_dir = host_dep_libs.zstd.build(host_triple)
        # TODO(haowei): Address the libxml2 config failure and reenable this.
        # libxml2_install_dir = host_dep_libs.libxml2.build(host_triple)

    def build_llvm(
        use_existing_llvm_checkout: config_types.Path | None = None,
        with_aot_inliner: bool = False,
    ) -> tuple[config_types.Path, config_types.Path]:
        with api.step.nest("llvm"):
            if not use_existing_llvm_checkout:
                llvm_src_dir, _ = api.git_checkout(
                    "https://llvm.googlesource.com/llvm-project",
                    revision=clang_version,
                )
                with api.context(cwd=llvm_src_dir):
                    api.git.apply_patchfile(api.resource("llvm.patch"))
            else:
                llvm_src_dir = use_existing_llvm_checkout

            llvm_build_dir = api.path.start_dir / "llvm_build"
            options = [
                f"-DCMAKE_MAKE_PROGRAM={cipd_dir / 'ninja'}",
                "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG:BOOL=ON",
                "-DCMAKE_INSTALL_PREFIX=",
                "-DLLVM_ENABLE_LTO=OFF",
                f"-DCMAKE_TOOLCHAIN_FILE={checkout.root_dir.joinpath('scripts', 'clang', 'ToolChain.cmake')}",
                f"-DCMAKE_SYSROOT={sysroot_dir}",
            ]
            options.extend(
                api.toolchain.default_target_sysroot_flags(
                    linux_sysroot=sysroot_dir, fuchsia_sdk=cipd_dir / "sdk"
                )
            )
            options.extend(api.toolchain.zstd_deps_flags(zstd_install_dir))

            if with_aot_inliner:
                inliner_model_dir = api.path.start_dir.joinpath(
                    "inliner_model", "linux-amd64"
                )
                options.extend(
                    api.toolchain.toolchain_ml_inliner_flags(
                        inliner_model_dir, inliner_model_dir / "tensorflow"
                    )
                )
                options.extend(
                    [
                        "-DCMAKE_INSTALL_RPATH_USE_LINK_PATH=ON",
                    ]
                )
            else:
                options.extend(
                    [
                        f"-Dcpuinfo_DIR:PATH={cpuinfo_install_dir.joinpath('share', 'cpuinfo')}",
                        f"-Druy_DIR:PATH={ruy_install_dir.joinpath('lib', 'cmake', 'ruy')}",
                        f"-Dabsl_DIR:PATH={absl_install_dir.joinpath('lib', 'cmake', 'absl')}",
                        f"-DEigen3_DIR:PATH={eigen_install_dir.joinpath('share', 'eigen3', 'cmake')}",
                        f"-DNEON_2_SSE_DIR:PATH={neon2sse_install_dir.joinpath('lib', 'cmake', 'NEON_2_SSE')}",
                        f"-DFlatBuffers_DIR:PATH={flatbuffers_install_dir.joinpath('lib', 'cmake', 'flatbuffers')}",
                        f"-Dgemmlowp_DIR:PATH={gemmlowp_install_dir.joinpath('lib', 'cmake', 'gemmlowp')}",
                        f"-Dtensorflow-lite_DIR:PATH={tensorflow_install_dir.joinpath('lib', 'cmake', 'tensorflow-lite')}",
                        f"-DTENSORFLOW_SRC_DIR:PATH={host_dep_libs.tensorflow.src_dir}",
                        "-DLLVM_HAVE_TFLITE:BOOL=ON",
                    ]
                )
            options.extend(
                [
                    f"-DPython3_EXECUTABLE={api.toolchain.python3_path}",
                ]
            )
            api.cmake(
                step_name="configure",
                src_dir=llvm_src_dir / "llvm",
                build_dir=llvm_build_dir,
                extra_args=options
                + [
                    "-C",
                    llvm_src_dir
                    / "clang"
                    / "cmake"
                    / "caches"
                    / "Fuchsia-stage2.cmake",
                ],
            )
            api.ninja(
                "build",
                ["toolchain-distribution"],
                ninja_jobs=ninja_jobs,
                build_dir=llvm_build_dir,
            )

            # Create the Clang toolchain.
            clang_dir = api.path.start_dir / "clang"
            with api.context(env={"DESTDIR": str(clang_dir)}):
                api.ninja(
                    "install",
                    ["install-toolchain-distribution"],
                    ninja_jobs=ninja_jobs,
                    build_dir=llvm_build_dir,
                )
            api.step(
                "generate runtimes.json",
                cmd=[
                    "vpython3",
                    checkout.root_dir.joinpath(
                        "scripts", "clang", "generate_runtimes.py"
                    ),
                    f"--clang-prefix={clang_dir}",
                    f"--sdk-dir={sdk_dir}",
                    f"--build-id-dir={clang_dir.joinpath('lib', 'debug', '.build-id')}",
                ],
                stdout=api.raw_io.output_text(
                    leak_to=clang_dir.joinpath("lib", "runtime.json"),
                    add_output_log=True,
                ),
            )

            # Upload the Clang binaries to CAS.
            api.cas_util.upload(clang_dir, step_name="archive clang")
            return llvm_src_dir, clang_dir

    llvm_src_dir, clang_dir = build_llvm(with_aot_inliner=False)

    # Use the just built Clang toolchain to build Fuchsia.
    checkout.clang_toolchain_dir = clang_dir

    with api.step.nest("corpus"):
        corpus_dir = api.path.start_dir / "corpus"

        if props.cas_corpus:
            # Fetch existing corpus instead of building them.
            api.cas_util.download(digest=props.cas_corpus, output_dir=corpus_dir)
            pass
        else:
            for target_arch, fint_params_path in props.fint_params_paths.items():
                with api.step.nest(target_arch):
                    fint_params = api.file.read_text(
                        "read fint params",
                        checkout.root_dir / fint_params_path,
                        test_data='field: "value"',
                    )
                    fint_params += 'gn_args: "clang_embed_bitcode = true"\n'
                    fint_params += 'gn_args: "clang_ml_inliner = false"\n'
                    api.file.write_text(
                        "write fint params",
                        checkout.root_dir / fint_params_path,
                        fint_params,
                    )

                    # Build Fuchsia for each target architecture...
                    build_result = api.build.with_options(
                        checkout=checkout,
                        fint_params_path=fint_params_path,
                        build_dir=checkout.root_dir.joinpath("out", target_arch),
                        clean_check=False,
                    )
                    assert build_result is not None

                    with api.step.nest("check binary sizes") as presentation:
                        presentation.logs["binary sizes JSON output"] = api.json.dumps(
                            build_result.binary_sizes, indent=2
                        )

                    # ...and extract IR from the generated object files.
                    with api.context(
                        env={
                            "PYTHONPATH": str(
                                llvm_src_dir / "llvm" / "utils" / "mlgo-utils"
                            )
                        }
                    ):
                        api.step(
                            "extract_ir",
                            [
                                "vpython3",
                                llvm_src_dir
                                / "llvm"
                                / "utils"
                                / "mlgo-utils"
                                / "mlgo"
                                / "corpus"
                                / "extract_ir.py",
                                "--cmd_filter=^-O2|-Os|-Oz$",
                                f"--input={build_result.compdb_path}",
                                "--input_type=json",
                                f"--llvm_objcopy_path={build_result.tool('llvm-objcopy')}",
                                f"--output_dir={corpus_dir / target_arch}",
                            ],
                        )

            # Combine IR from both builds into a single training corpus.
            with api.context(
                env={"PYTHONPATH": str(llvm_src_dir / "llvm" / "utils" / "mlgo-utils")}
            ):
                api.step(
                    "combine training corpus",
                    [
                        "vpython3",
                        llvm_src_dir
                        / "llvm"
                        / "utils"
                        / "mlgo-utils"
                        / "mlgo"
                        / "corpus"
                        / "combine_training_corpus.py",
                        f"--root_dir={corpus_dir}",
                    ],
                )

            # Upload the corpus to CAS.
            api.cas_util.upload(corpus_dir, step_name="archive corpus")

    with api.step.nest("trace"):
        vocab_dir = api.path.start_dir / "vocab"
        api.file.ensure_directory("ensure vocab directory", vocab_dir)

        default_trace_dir = api.path.start_dir / "default_trace"

        docker_run(
            api,
            pyscript="compiler_opt/tools/generate_default_trace.py",
            step_name="generate default trace",
            args=[
                f"--data_path={corpus_dir}",
                f"--output_path={default_trace_dir}",
                f"--gin_files={'/ml-compiler-opt/compiler_opt/rl/inlining/gin_configs/common.gin'}",
                f"--gin_bindings=clang_path='{clang_dir.joinpath('bin', 'clang')}'",
                f"--gin_bindings=llvm_size_path='{clang_dir.joinpath('bin', 'llvm-size')}'",
                "--sampling_rate=0.2",
            ],
        )

        api.cas_util.upload(default_trace_dir, step_name="archive default trace")

        docker_run(
            api,
            pyscript="compiler_opt/tools/generate_vocab.py",
            step_name="generate default vocab",
            args=[
                f"--gin_files={'/ml-compiler-opt/compiler_opt/rl/inlining/gin_configs/common.gin'}",
                f"--input={default_trace_dir}",
                f"--output_dir={vocab_dir}",
            ],
        )

        api.cas_util.upload(vocab_dir, step_name="archive default vocab")

    with api.step.nest("warmstart"):
        # Train a behavioral cloning model based on the above trace, that mimics
        # default inlining behavior. This is the 'warmstart' model.
        warmstart_dir = api.path.start_dir / "warmstart"

        docker_run(
            api,
            pyscript="compiler_opt/rl/train_bc.py",
            step_name="train bc",
            args=[
                f"--root_dir={warmstart_dir}",
                f"--data_path={default_trace_dir}",
                f"--gin_files={'/ml-compiler-opt/compiler_opt/rl/inlining/gin_configs/behavioral_cloning_nn_agent.gin'}",
            ],
        )

        api.cas_util.upload(warmstart_dir, step_name="archive warmstart")

    with api.step.nest("train"):
        # Starting from the 'warmstart' model, train the optimized model.
        model_dir = api.path.start_dir / "model"

        if props.training_mode == TrainingMode.RL:
            args = [
                f"--root_dir={model_dir}",
                f"--data_path={corpus_dir}",
                f"--gin_files={'/ml-compiler-opt/compiler_opt/rl/inlining/gin_configs/ppo_nn_agent.gin'}",
                f"--gin_bindings=clang_path='{clang_dir.joinpath('bin', 'clang')}'",
                f"--gin_bindings=llvm_size_path='{clang_dir.joinpath('bin', 'llvm-size')}'",
                f"--gin_bindings=train_eval.warmstart_policy_dir='{warmstart_dir / 'saved_policy'}'",
                "--gin_bindings=train_eval.use_random_network_distillation=False",
            ]
            if props.num_iterations:
                args.append(
                    f"--gin_bindings=train_eval.num_policy_iterations={int(props.num_iterations)}"
                )
            docker_run(
                api,
                pyscript="compiler_opt/rl/train_locally.py",
                step_name="train locally",
                args=args,
                env={"TF_CPP_MIN_LOG_LEVEL": 2},
            )

        elif props.training_mode == TrainingMode.ES:
            args = [
                f"--output_path={model_dir}",
                f"--train_corpora={corpus_dir}",
                "--gin_files=/ml-compiler-opt/compiler_opt/es/inlining/gin_configs/inlining.gin",
                "--gin_files=/ml-compiler-opt/compiler_opt/es/inlining/gin_configs/blackbox_learner.gin",
                f"--gin_bindings=clang_path='{clang_dir.joinpath('bin', 'clang')}'",
                f"--gin_bindings=llvm_size_path='{clang_dir.joinpath('bin', 'llvm-size')}'",
                f"--gin_bindings=inlining.config.get_observation_processing_layer_creator.quantile_file_dir='{vocab_dir}'",
            ]
            num_iterations = 100
            if props.num_iterations:
                num_iterations = props.num_iterations
            args.append(
                f"--gin_bindings=BlackboxLearnerConfig.total_steps={num_iterations}"
            )
            docker_run(
                api,
                pyscript="compiler_opt/es/es_trainer.py",
                step_name="train locally",
                args=args,
                env={"TF_CPP_MIN_LOG_LEVEL": 2},
            )

        else:
            raise api.step.InfraFailure("Unsupported training mode")  # pragma no cover

        api.cas_util.upload(model_dir, step_name="archive model")

    if props.training_mode == TrainingMode.RL:
        saved_policy_dir = model_dir / "saved_policy"
    elif props.training_mode == TrainingMode.ES:
        # In ES traner's output, instead of containing a single trained
        # model, it now contains model generated from every iteration
        # 1 or 2 optimal models.
        # Find the best_policy directory by using "best_policy_" keyword.
        policies_dir = model_dir / "saved_policies"
        best_policy_paths = api.file.glob_paths(
            "look for best policy_paths",
            policies_dir,
            "best_policy_*_step_*",
            test_data=[
                str(policies_dir / "best_policy_0.21223158265447029_step_0"),
            ],
        )
        if not best_policy_paths:
            raise api.step.InfraFailure(
                "best_policy directory not found"
            )  # pragma: no cover

        saved_policy_dir = best_policy_paths[0]
    else:
        raise api.step.InfraFailure("Unsupported training mode")  # pragma no cover

    if api.buildbucket.build.builder.bucket == "prod":
        api.cipd_util.upload_package(
            "fuchsia/model/inlining",
            saved_policy_dir,
            search_tag={"git_revision": revision},
        )

    # TODO(phosek): We would ideally read the targets from Jiri manifest as:
    # for platform in package_data[0]["platforms"]:
    #     if not platform in PLATFORM_TO_TARGET:
    #         continue
    with api.step.nest("generate"):
        for platform in sorted(PLATFORM_TO_TARGET.keys()):
            with api.step.nest(platform):
                inliner_model_dir = api.path.start_dir.joinpath(
                    "inliner_model", platform
                )
                api.file.ensure_directory("ensure dir", inliner_model_dir)

                docker_run(
                    api,
                    pyscript="../usr/local/bin/saved_model_cli",
                    step_name="aot compile model",
                    args=[
                        "aot_compile_cpu",
                        "--multithreading=false",
                        f"--dir={saved_policy_dir}",
                        "--tag_set=serve",
                        "--signature_def_key=action",
                        f"--output_prefix={inliner_model_dir / 'InlinerSizeModel'}",
                        "--cpp_class=llvm::InlinerSizeModel",
                        f"--target_triple={PLATFORM_TO_TARGET[platform]}",
                    ],
                )

                with api.docker.create(
                    REGISTRY_URL + "/" + IMAGE_NAME + ":" + ML_COMPILER_OPT_TAG,
                    [
                        "python3",
                        "-c",
                        "import importlib.util, os; print(os.path.dirname(importlib.util.find_spec('tensorflow').origin))",
                    ],
                ) as container:
                    tensorflow_aot_path = api.docker.start(
                        container, attach=True, stdout=api.raw_io.output_text()
                    ).stdout.strip()
                    api.file.ensure_directory(
                        "ensure dir", inliner_model_dir / "tensorflow"
                    )
                    api.docker.copy(
                        container,
                        [
                            f"{tensorflow_aot_path}/include",
                            f"{tensorflow_aot_path}/xla_aot_runtime_src",
                        ],
                        inliner_model_dir / "tensorflow",
                    )

                api.cas_util.upload(
                    inliner_model_dir, step_name="archive inliner model"
                )

                if api.buildbucket.build.builder.bucket == "prod":
                    api.cipd_util.upload_package(
                        f"fuchsia/model/inlining/{platform}",
                        inliner_model_dir,
                        search_tag={"git_revision": revision},
                    )

    with api.step.nest("evaluate"):
        # Evaluate trained policy on a corpus.
        performance_report = api.path.start_dir / "performance_report"
        docker_run(
            api,
            pyscript="compiler_opt/tools/generate_default_trace.py",
            step_name="evaluate trained policy",
            args=[
                f"--data_path={corpus_dir}",
                f"--policy_path={saved_policy_dir}",
                f"--output_performance_path={performance_report}",
                f"--gin_files={'/ml-compiler-opt/compiler_opt/rl/inlining/gin_configs/common.gin'}",
                f"--gin_bindings=clang_path='{clang_dir.joinpath('bin', 'clang')}'",
                f"--gin_bindings=llvm_size_path='{clang_dir.joinpath('bin', 'llvm-size')}'",
                "--sampling_rate=0.2",
            ],
            env={"TF_CPP_MIN_LOG_LEVEL": 2},
        )
        api.cas_util.upload(
            api.path.start_dir,
            [performance_report],
            step_name="archive performance report",
        )

        if not props.skip_evaluation:
            # Evaluate trained policy on Fuchsia.
            _, clang_dir = build_llvm(
                use_existing_llvm_checkout=llvm_src_dir, with_aot_inliner=True
            )

            # Use the just built Clang toolchain to build Fuchsia.
            checkout.clang_toolchain_dir = clang_dir

            with api.step.nest("fuchsia"):
                corpus_dir = api.path.start_dir / "corpus"

                for target_arch, fint_params_path in props.fint_params_paths.items():
                    with api.step.nest(target_arch):
                        # Build Fuchsia for each target architecture...
                        build_result = api.build.with_options(
                            checkout=checkout,
                            fint_params_path=fint_params_path,
                            build_dir=checkout.root_dir.joinpath("out", target_arch),
                            clean_check=False,
                        )
                        assert build_result is not None

                        with api.step.nest("check binary sizes") as presentation:
                            presentation.logs["binary sizes JSON output"] = (
                                api.json.dumps(build_result.binary_sizes, indent=2)
                            )


def docker_run(
    api: DEPS,
    pyscript: str,
    args: Sequence[str] | None = None,
    env: Mapping[str, Any] | None = None,
    **kwargs: Any,
) -> None:
    cmd = [
        "python3",
        "/ml-compiler-opt/" + pyscript,
    ]
    if args:
        cmd.extend(args)
    updated_env = {"PYTHONPATH": "/ml-compiler-opt"}
    if env:
        updated_env.update(env)
    api.docker.run(
        image=REGISTRY_URL + "/" + IMAGE_NAME + ":" + ML_COMPILER_OPT_TAG,
        cmd_args=cmd,
        dir_mapping=[
            (api.path.start_dir, api.path.start_dir),
            (
                api.path.start_dir / "vocab",
                "/ml-compiler-opt/compiler_opt/rl/inlining/vocab",
            ),
        ],
        cwd="/ml-compiler-opt",
        env=updated_env,
        **kwargs,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.buildbucket_util.test("default", bucket="prod")
        + api.properties(
            InputProperties(
                manifest="fuchsia",
                remote="https://fuchsia.googlesource.com/fuchsia",
                fint_params_paths={
                    "arm64": "specs/clang-ml-training-arm64.fint.textproto",
                    "x64": "specs/clang-ml-training-x64.fint.textproto",
                },
            )
        )
    )
    yield (
        api.buildbucket_util.test("with_existing_corpus", bucket="prod")
        + api.properties(
            InputProperties(
                manifest="fuchsia",
                remote="https://fuchsia.googlesource.com/fuchsia",
                fint_params_paths={
                    "arm64": "specs/clang-ml-training-arm64.fint.textproto",
                    "x64": "specs/clang-ml-training-x64.fint.textproto",
                },
                cas_corpus="a" * 40,
            )
        )
    )
    yield (
        api.buildbucket_util.test("num_iterations", bucket="prod")
        + api.properties(
            InputProperties(
                manifest="fuchsia",
                remote="https://fuchsia.googlesource.com/fuchsia",
                fint_params_paths={
                    "arm64": "specs/clang-ml-training-arm64.fint.textproto",
                    "x64": "specs/clang-ml-training-x64.fint.textproto",
                },
                num_iterations=5000,
            )
        )
    )
    yield (
        api.buildbucket_util.test("num_iterations_es", bucket="prod")
        + api.properties(
            InputProperties(
                manifest="fuchsia",
                remote="https://fuchsia.googlesource.com/fuchsia",
                fint_params_paths={
                    "arm64": "specs/clang-ml-training-arm64.fint.textproto",
                    "x64": "specs/clang-ml-training-x64.fint.textproto",
                },
                num_iterations=50,
                clang_revision="62adc83c918b1b55f70e4ee33c727b040da2a9ed",
                training_mode="ES",
            )
        )
    )
