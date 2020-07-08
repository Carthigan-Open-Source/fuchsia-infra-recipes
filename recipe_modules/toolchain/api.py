# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api


class ToolchainApi(recipe_api.RecipeApi):
    """Helpers for building Fuchsia toolchains."""

    def finalize_runtimes(
        self, name, spec, path, build_id_subpath, readelf, dump_syms=None
    ):
        """Given a spec in the schema of runtime.json, add debug binaries and
        output the final results to a file.

        Debug binaries are found in the build-id repo. Breakpad sym files are
        generated and added if dump_syms is supplied.

        Args:
          name (str): Step name.
          spec (list): The runtime spec.
            //zircon/public/gn/toolchain/clang.gni:clang_runtime sets the schema.
          path (Path): The path where runtime.json will be generated.
          build_id_subpath (str): The subpath relative to path where the
            build-id repo lives.
          readelf (Path): The path to a readelf binary.
          dump_syms (Path or None): An optional path to dump_syms for
            generating Breakpad symbols.
        """
        runtimes_args = [
            "--dir",
            path,
            "--build-id-repo",
            build_id_subpath,
            "--readelf",
            readelf,
        ]
        if dump_syms:
            runtimes_args += ["--dump_syms", dump_syms]
        self.m.python(
            name,
            script=self.resource("runtimes.py"),
            venv=True,
            args=runtimes_args,
            stdin=self.m.json.input(spec),
            stdout=self.m.json.output(
                leak_to=path.join("runtime.json"), name="runtime.json"
            ),
        )
