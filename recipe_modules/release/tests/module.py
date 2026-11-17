# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.release.tests.module import InputProperties

from RECIPE_MODULES.fuchsia import release as release_module
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    path: path_module.API
    release: release_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    release: release_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
    // Git ref to search release versions on.
    string ref = 1;

    // Release date as YYYYMMDD.
    string date = 2;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    repo_path = api.path.start_dir
    if not api.release.ref_to_release_version(ref=props.ref, repo_path=repo_path):
        raise api.step.StepFailure("not a release version")
    api.release.get_branches(repo_path=repo_path)
    with api.step.nest("parent step") as presentation:
        m = api.release.get_major_number(repo_path=repo_path)
        api.release.write_major_number(m + 1, repo_path=repo_path)
        api.release.ref_to_release_version(ref=props.ref, repo_path=repo_path)
        release_branches = api.release.get_branches(repo_path=repo_path)
        presentation.properties["release_branches"] = release_branches
        api.release.set_output_properties(
            presentation,
            props.ref,
            api.release.ReleaseVersion.from_string("0.20191019.1.2"),
            "https://fuchsia.googlesource.com/integration",
        )
    api.release.get_initial_release_version(
        date=props.date,
        candidate_version_increment=1,
        release_version_initialization=100,
        repo_path=repo_path,
    )
    api.release.get_initial_release_version(
        date=props.date,
        candidate_version_increment=0,
        release_version_initialization=0,
        repo_path=repo_path,
    )
    api.release.get_next_release_version(
        ref=props.ref,
        date=props.date,
        repo_path=repo_path,
        release_version_initialization=100,
        candidate_version_increment=1,
    )
    api.release.get_next_release_version(
        ref=props.ref,
        date=props.date,
        repo_path=repo_path,
        release_version_initialization=100,
        candidate_version_increment=0,
    )
    api.release.get_next_release_version(
        ref=props.ref,
        date=props.date,
        repo_path=repo_path,
        release_version_initialization=0,
        candidate_version_increment=100,
    )

    api.release.get_next_candidate_version(
        ref=props.ref,
        candidate_version_increment=0,
        repo_path=repo_path,
    )
    api.release.get_next_candidate_version(
        ref=props.ref,
        candidate_version_increment=1,
        repo_path=repo_path,
    )

    api.release.get_next_candidate_version(
        ref=props.ref,
        candidate_version_increment=100,
        repo_path=repo_path,
    )
    api.release.get_next_candidate_version(
        ref=props.ref,
        candidate_version_increment=0,
        add_track=True,
        repo_path=repo_path,
    )
    api.release.get_next_candidate_version(
        ref=props.ref,
        candidate_version_increment=1,
        add_track=True,
        repo_path=repo_path,
    )
    api.release.get_next_candidate_version(
        ref=props.ref,
        candidate_version_increment=100,
        add_track=True,
        repo_path=repo_path,
    )
    api.release.get_release_versions(
        ref=props.ref, date=props.date, repo_path=repo_path
    )
    api.release.get_next_candidate_version(
        ref="not_a_tag",
        candidate_version_increment=0,
        repo_path=repo_path,
    )
    api.release.get_next_candidate_version(
        ref="not_a_tag",
        candidate_version_increment=1,
        repo_path=repo_path,
    )
    api.release.get_next_candidate_version(
        ref="not_a_tag",
        candidate_version_increment=100,
        repo_path=repo_path,
    )
    api.release.get_current_release_version(repo_path=repo_path)
    api.release.lookup_builds(
        builders=["a/b/c", "d/e/f"],
        revision=props.ref,
        remote="https://fuchsia.googlesource.com/integration",
    )
    api.release.shorten_revision(revision=props.ref)
    assert api.release.validate_branch("releases/abc")
    assert not api.release.validate_branch("releases/abc/def")
    assert api.release.get_milestone_from_branch("releases/f12", "f") == 12
    got = api.release.format_commit_message(
        "Foo\n\nbar\nbaz\n", footers=["Hi: bye", "Hello: goodbye"]
    )
    want = f"""[release] Foo

bar
baz

Hi: bye
Hello: goodbye
Release-Operation-Build: {api.buildbucket.build_url()}"""
    assert got == want


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    test_tags = [
        "releases/0.20191019.1.2",
        "releases/0.20191019.1.1",
        "releases/0.20191019.0.1",
        "releases/0.20191018.0.1",
        "releases/0.20191017.1.10",
        "not_a_release_version",
        "releases/0.20191017.1.9",
    ]
    yield (
        api.test("basic")
        + api.properties(InputProperties(date="20191019", ref="foo"))
        + api.release.ref_to_release_version("releases/0.20191019.1.1")
        + api.release.get_branches(["main", "releases/foo", "releases/bar"])
        + api.release.ref_to_release_version(
            "releases/0.20191019.1.1", nesting="parent step"
        )
        + api.release.get_branches(
            ["main", "releases/foo", "releases/bar"], nesting="parent step"
        )
        + api.release.ref_to_release_version("releases/0.20191019.1.1", rep=2)
        + api.release.ref_to_release_version("releases/0.20191019.1.1", rep=3)
        + api.release.ref_to_release_version("releases/0.20191019.1.1", rep=4)
        + api.release.ref_to_release_version("releases/0.20191019.1.1", rep=5)
        + api.release.ref_to_release_version("", rep=4, retcode=1)
        + api.step_data(
            "get release versions on foo",
            api.raw_io.stream_output_text("\n".join(test_tags)),
        )
        + api.step_data(
            "get release versions on foo (2)",
            api.raw_io.stream_output_text("\n".join(test_tags)),
        )
        + api.release.get_major_number(1)
        + api.release.get_major_number(2, nesting="parent step")
    )
    yield (
        api.test("not_a_release_version", status="FAILURE")
        + api.properties(InputProperties(date="20191019", ref="foo"))
        + api.release.ref_to_release_version("not_a_release_version")
    )
