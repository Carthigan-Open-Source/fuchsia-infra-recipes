# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.


class ExternalProject:

    def __init__(self, instance):
        self._api = instance._api
        self._toolchain_dir = instance.toolchain_dir
        self._sysroot_dir = instance.sysroot_dir
        self._manifest = instance._manifest
        self._compiler_wrapper = instance._compiler_wrapper

    def checkout(self, git, ref):
        checkout_dir, revision = self._api.git_checkout(git, revision=ref)
        if self._manifest:
            git_checkout = self._manifest.directories[str(checkout_dir)].git_checkout
            git_checkout.repo_url = git
            git_checkout.revision = revision
        return checkout_dir

    def _common_cmake_args(self):
        # TODO: replace it with toolchain file.
        arguments = {
            "ninja": self._api.ninja.path,
            "target_sysroot": self._sysroot_dir,
            "compiler_wrapper": self._compiler_wrapper,
            "install_prefix": "",
        }
        arguments.update(
            self._api.toolchain.toolchain_base_args(
                self._api.platform.name, self._toolchain_dir
            )
        )
        options = self._api.toolchain.toolchain_base_flags(self._api.platform.name)
        if self._api.platform.is_win:
            options.extend(
                [
                    "-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded",
                    # The above flag was added in CMake 3.15, but some
                    # dependencies have earlier minimum versions. This policy
                    # switch applies the above flag to these as well.
                    "-DCMAKE_POLICY_DEFAULT_CMP0091=NEW",
                ]
            )
        if self._compiler_wrapper:
            options.extend(self._api.toolchain.compiler_wrapper_flags())
        return [option.format(**arguments) for option in options]

    def _build(self, name, src_dir, target_triple, cmake_args, use_dest_dir=True):
        cmake_args = cmake_args[:]
        cmake_args.extend(
            [
                f"-DCMAKE_C_FLAGS=--target={target_triple}",
                f"-DCMAKE_CXX_FLAGS=--target={target_triple}",
                f"-DCMAKE_ASM_FLAGS=--target={target_triple}",
            ]
        )
        build_dir = self._api.path.start_dir.joinpath(f"build-{name}-{target_triple}")
        self._api.file.ensure_directory(
            f"create build dir for {name} for {target_triple}",
            build_dir,
        )
        install_dir = self._api.path.start_dir.joinpath(
            f"install-{name}-{target_triple}"
        )
        self._api.file.ensure_directory(
            f"create install dir for {name} for {target_triple}",
            install_dir,
        )
        self._api.cmake.build_with_ninja(
            src_dir=src_dir,
            build_type="Release",
            extra_args=(
                cmake_args
                if use_dest_dir
                else cmake_args
                + [
                    f"-DCMAKE_INSTALL_PREFIX={install_dir}",
                ]
            ),
            build_dir=build_dir,
            install_dir=install_dir if use_dest_dir else None,
        )
        return install_dir
