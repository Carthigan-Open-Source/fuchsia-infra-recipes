# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.


class ExternalProject:

    def __init__(self, instance):
        self.m = instance.m
        self._toolchain_dir = instance.toolchain_dir
        self._sysroot_dir = instance.sysroot_dir
        self._manifest = instance._manifest
        self._compiler_wrapper = instance._compiler_wrapper

    def checkout(self, git, ref):
        checkout_dir, revision = self.m.git_checkout(git, revision=ref)
        if self._manifest:
            git_checkout = self._manifest.directories[str(checkout_dir)].git_checkout
            git_checkout.repo_url = git
            git_checkout.revision = revision
        return checkout_dir

    def _comon_cmake_args(self):
        # TODO: replace it with toolchain file.
        arguments = {"ninja": self.m.ninja.path}
        arguments.update(
            {
                "win": {
                    "cc": self._toolchain_dir.joinpath("bin", "clang-cl.exe"),
                    "cxx": self._toolchain_dir.joinpath("bin", "clang-cl.exe"),
                    "ar": self._toolchain_dir.joinpath("bin", "llvm-lib.exe"),
                    "ld": self._toolchain_dir.joinpath("bin", "lld-link.exe"),
                    "mt": self._toolchain_dir.joinpath("bin", "llvm-mt.exe"),
                    "nm": self._toolchain_dir.joinpath("bin", "llvm-nm.exe"),
                    "objcopy": self._toolchain_dir.joinpath("bin", "llvm-objcopy.exe"),
                    "objdump": self._toolchain_dir.joinpath("bin", "llvm-objdump.exe"),
                    "ranlib": self._toolchain_dir.joinpath("bin", "llvm-ranlib.exe"),
                    "rc": self._toolchain_dir.joinpath("bin", "llvm-rc.exe"),
                    "readelf": self._toolchain_dir.joinpath("bin", "llvm-readelf.exe"),
                    "strip": self._toolchain_dir.joinpath("bin", "llvm-strip.exe"),
                },
                "mac": {
                    "cc": self._toolchain_dir.joinpath("bin", "clang"),
                    "cxx": self._toolchain_dir.joinpath("bin", "clang++"),
                    "ar": self._toolchain_dir.joinpath("bin", "llvm-ar"),
                    "ld": "/usr/bin/ld",
                    "libtool": self._toolchain_dir.joinpath(
                        "bin", "llvm-libtool-darwin"
                    ),
                    "lipo": self._toolchain_dir.joinpath("bin", "llvm-lipo"),
                    "nm": self._toolchain_dir.joinpath("bin", "llvm-nm"),
                    "objcopy": self._toolchain_dir.joinpath("bin", "llvm-objcopy"),
                    "objdump": self._toolchain_dir.joinpath("bin", "llvm-objdump"),
                    "ranlib": self._toolchain_dir.joinpath("bin", "llvm-ranlib"),
                    "readelf": self._toolchain_dir.joinpath("bin", "llvm-readelf"),
                    "strip": self._toolchain_dir.joinpath("bin", "llvm-strip"),
                },
                "linux": {
                    "cc": self._toolchain_dir.joinpath("bin", "clang"),
                    "cxx": self._toolchain_dir.joinpath("bin", "clang++"),
                    "ar": self._toolchain_dir.joinpath("bin", "llvm-ar"),
                    "ld": self._toolchain_dir.joinpath("bin", "ld.lld"),
                    "nm": self._toolchain_dir.joinpath("bin", "llvm-nm"),
                    "objcopy": self._toolchain_dir.joinpath("bin", "llvm-objcopy"),
                    "objdump": self._toolchain_dir.joinpath("bin", "llvm-objdump"),
                    "ranlib": self._toolchain_dir.joinpath("bin", "llvm-ranlib"),
                    "readelf": self._toolchain_dir.joinpath("bin", "llvm-readelf"),
                    "strip": self._toolchain_dir.joinpath("bin", "llvm-strip"),
                },
            }[self.m.platform.name]
        )
        options = [
            "-DCMAKE_MAKE_PROGRAM={ninja}",
            "-DCMAKE_INSTALL_PREFIX=",
            "-DCMAKE_C_COMPILER={cc}",
            "-DCMAKE_CXX_COMPILER={cxx}",
            "-DCMAKE_ASM_COMPILER={cc}",
        ]
        options.extend(
            {
                "linux": [
                    "-DCMAKE_AR={ar}",
                    "-DCMAKE_LINKER={ld}",
                    "-DCMAKE_NM={nm}",
                    "-DCMAKE_OBJCOPY={objcopy}",
                    "-DCMAKE_OBJDUMP={objdump}",
                    "-DCMAKE_RANLIB={ranlib}",
                    "-DCMAKE_READELF={readelf}",
                    "-DCMAKE_STRIP={strip}",
                ],
                "mac": [
                    "-DCMAKE_LIBTOOL={libtool}",
                    "-DCMAKE_LIPO={lipo}",
                ],
                "win": [
                    "-DCMAKE_AR={ar}",
                    "-DCMAKE_LINKER={ld}",
                    "-DCMAKE_NM={nm}",
                    "-DCMAKE_OBJCOPY={objcopy}",
                    "-DCMAKE_OBJDUMP={objdump}",
                    "-DCMAKE_RANLIB={ranlib}",
                    "-DCMAKE_READELF={readelf}",
                    "-DCMAKE_STRIP={strip}",
                    # TODO(phosek): reenable once we update the host toolchain
                    # "-DCMAKE_RC_COMPILER={rc}",
                    # "-DCMAKE_MT={mt}",
                ],
            }[self.m.platform.name]
        )
        options.extend(
            [
                f"-DCMAKE_SYSROOT={self._sysroot_dir}",
            ]
        )
        if self._compiler_wrapper:
            options.extend(
                [
                    f"-DCMAKE_C_COMPILER_LAUNCHER={self._compiler_wrapper}",
                    f"-DCMAKE_CXX_COMPILER_LAUNCHER={self._compiler_wrapper}",
                    f"-DCMAKE_ASM_COMPILER_LAUNCHER={self._compiler_wrapper}",
                ]
            )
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
        build_dir = self.m.path.start_dir.joinpath(f"build-{name}-{target_triple}")
        self.m.file.ensure_directory(
            f"create build dir for {name} for {target_triple}",
            build_dir,
        )
        install_dir = self.m.path.start_dir.joinpath(f"install-{name}-{target_triple}")
        self.m.file.ensure_directory(
            f"create install dir for {name} for {target_triple}",
            install_dir,
        )
        self.m.cmake.build_with_ninja(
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
