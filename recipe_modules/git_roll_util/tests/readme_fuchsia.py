# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    git_roll_util as git_roll_util_module,
    gitiles as gitiles_module,
)
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    file as file_module,
    path as path_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    context: context_module.API
    git_roll_util: git_roll_util_module.API
    path: path_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    gitiles: gitiles_module.TEST_API
    path: path_module.TEST_API


def RunSteps(api: DEPS) -> None:
    roll = api.git_roll_util.get_roll(
        repo_url="https://fuchsia.googlesource.com/third_party/foo",
        repo_short_name="foo",
        old_rev="123abc",
        new_rev="456def",
    )
    parent_dir = api.path.start_dir / "parent"
    with api.context(cwd=parent_dir):
        api.git_roll_util.update_readme_fuchsia(
            parent_dir / "README.fuchsia",
            fetch_cwd=parent_dir / "project",
            roll=roll,
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    readme_path = api.path.start_dir.joinpath("parent", "README.fuchsia")
    rev = api.gitiles.hash("fake A hash 0")

    # Common path: no GitOrigin-RevId footer, so Revision is rewritten to
    # roll.new_revision. Keeps its expectation JSON to pin fetch_cwd and the
    # git add cwd/pathspec when README.fuchsia sits outside fetch_cwd.
    yield (
        api.buildbucket_util.test("updates_revision")
        + api.path.exists(readme_path)
        + api.gitiles.log("log foo", "A", n=1)
        + api.step_data(
            "read README.fuchsia",
            api.file.read_text(
                "URL: https://upstream.example.com/foo\nRevision: 123abc"
            ),
        )
    )

    yield (
        api.buildbucket_util.test("missing_readme")
        + api.gitiles.log("log foo", "A", n=1)
        + api.post_process(post_process.DoesNotRun, "read README.fuchsia")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("missing_revision_field")
        + api.path.exists(readme_path)
        + api.gitiles.log("log foo", "A", n=1)
        + api.step_data(
            "read README.fuchsia",
            api.file.read_text("URL: https://upstream.example.com/foo\nVersion: 1.0"),
        )
        + api.post_process(post_process.DoesNotRun, "git fetch")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("copybara_footer")
        + api.path.exists(readme_path)
        + api.gitiles.log(
            "log foo",
            "A",
            n=1,
            extra_footers={"GitOrigin-RevId": "upstream456"},
        )
        + api.step_data(
            "read README.fuchsia",
            api.file.read_text(
                "URL: https://upstream.example.com/foo\nRevision: 123abc"
            ),
        )
        + api.post_process(
            post_process.StepCommandContains,
            "git fetch",
            ["https://upstream.example.com/foo", "upstream456"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update README.fuchsia",
            ["URL: https://upstream.example.com/foo\nRevision: upstream456"],
        )
        + api.post_process(post_process.MustRun, "stage README.fuchsia")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("fetch_failed")
        + api.path.exists(readme_path)
        + api.gitiles.log("log foo", "A", n=1)
        + api.step_data(
            "read README.fuchsia",
            api.file.read_text(
                "URL: https://upstream.example.com/foo\nRevision: 123abc"
            ),
        )
        + api.step_data("git fetch", retcode=128)
        + api.post_process(post_process.DoesNotRun, "update README.fuchsia")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("already_up_to_date")
        + api.path.exists(readme_path)
        + api.gitiles.log("log foo", "A", n=1)
        + api.step_data(
            "read README.fuchsia",
            api.file.read_text(
                f"URL: https://upstream.example.com/foo\nRevision: {rev}"
            ),
        )
        + api.post_process(post_process.MustRun, "git fetch")
        + api.post_process(post_process.DoesNotRun, "update README.fuchsia")
        + api.post_process(post_process.DropExpectation)
    )
