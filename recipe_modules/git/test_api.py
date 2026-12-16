# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterable, Mapping

from recipe_engine import recipe_test_api


class GitTestApi(recipe_test_api.RecipeTestApi):
    def branch(
        self, step_name: str, branches: Iterable[str], remotes: bool = False
    ) -> recipe_test_api.TestData:
        test_data = "\n".join(
            [f"  {'origin/' if remotes else ''}{b}" for b in branches]
        )
        return self.step_data(step_name, stdout=self.m.raw_io.output_text(test_data))

    def get_all_remote_branch_heads(
        self, step_name: str, heads: Mapping[str, str]
    ) -> recipe_test_api.TestData:
        stdout = "\n".join(f"{revision}\t{name}" for name, revision in heads.items())
        return self.step_data(step_name, stdout=self.m.raw_io.output_text(stdout))

    def get_remote_branch_head(
        self, step_name: str, revision: str
    ) -> recipe_test_api.TestData:
        return self.get_all_remote_branch_heads(step_name, {"arbitrary": revision})

    def get_remote_ref(self, step_name: str, revision: str) -> recipe_test_api.TestData:
        stdout = f"{revision}\tarbitrary" if revision else ""
        return self.step_data(step_name, stdout=self.m.raw_io.output_text(stdout))

    def get_changed_files(
        self, step_name: str, files: Iterable[str]
    ) -> recipe_test_api.TestData:
        return self.step_data(
            step_name,
            stdout=self.m.raw_io.output_text("".join(f"{f}\x00" for f in files)),
        )

    def rev_parse(self, step_name: str, revision: str) -> recipe_test_api.TestData:
        return self.step_data(step_name, stdout=self.m.raw_io.output_text(revision))

    def get_commit_message(
        self, step_name: str, message: str
    ) -> recipe_test_api.TestData:
        return self.step_data(step_name, stdout=self.m.raw_io.output_text(message))

    def submodule_status(
        self, step_name: str, submodule: str
    ) -> recipe_test_api.TestData:
        return self.step_data(step_name, stdout=self.m.raw_io.output_text(submodule))

    def list_submodules(
        self, step_name: str, submodules: str
    ) -> recipe_test_api.TestData:
        return self.step_data(step_name, stdout=self.m.raw_io.output_text(submodules))

    def get_baked_commit(
        self, step_name: str | None, commit: str, retcode: int = 0
    ) -> recipe_test_api.TestData:
        log_step_name = f"{step_name}.git log" if step_name else "git log"
        return self.step_data(
            log_step_name,
            stdout=self.m.raw_io.output_text(commit),
            retcode=retcode,
        )
