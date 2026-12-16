# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""
Mirror release version from a source repository to a destination repository.
This is a workaround for tag mirroring limitations in Copybara with respect to
our release infrastructure.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.release.mirror_version import InputProperties

from RECIPE_MODULES.fuchsia import (
    git as git_module,
    git_checkout as git_checkout_module,
    raw_result as raw_result_module,
    release as release_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    context: context_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    raw_result: raw_result_module.API
    release: release_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    release: release_module.TEST_API


PROPERTIES = InputProperties

MIRROR_FOOTER = "GitOrigin-RevId"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> RawResult | None:
    # Checkout the source repository at HEAD; the build input isn't expected to
    # correspond to the source repository.
    src_checkout, _ = api.git_checkout(props.src_remote)

    # The build input is expected to contain a Gitiles commit corresponding to
    # the destination repository.
    dest_checkout, dest_rev = api.git_checkout(props.dest_remote)

    # A mirrored commit is always expected to have GitOrigin-RevId in its last
    # line. If not, then it's not a mirrored commit, and we have nothing to do.
    with api.context(cwd=dest_checkout):
        msg = api.git.get_commit_message(commit=dest_rev)

    src_rev = api.git.read_commit_footer(msg, MIRROR_FOOTER)
    if not src_rev:
        return RawResult(
            summary_markdown="Not a mirrored commit: no work to do.",
            status=common_pb2.SUCCESS,
        )

    # Ensure tags are visible.
    with api.context(cwd=src_checkout):
        api.git.fetch("origin", tags=True)

    with api.step.nest("resolve release version"):
        release_version = api.release.ref_to_release_version(
            src_rev,
            src_checkout,
        )
        if not release_version:
            return RawResult(
                summary_markdown="Mirrored commit is not a release version: no work to do.",
                status=common_pb2.SUCCESS,
            )

    with api.step.nest("mirror release version"):
        with api.context(cwd=dest_checkout):
            api.git.tag(release_version.tag_name)
            api.git.push(
                f"refs/tags/{release_version.tag_name}",
                dryrun=props.dry_run,
            )
        return RawResult(
            summary_markdown=f"Mirrored {release_version.tag_name}.",
            status=common_pb2.SUCCESS,
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.properties(
            InputProperties(
                src_remote="https://fuchsia.googlesource.com/src",
                dest_remote="https://fuchsia.googlesource.com/dest",
            )
        )
        + api.step_data(
            "get commit msg",
            api.raw_io.stream_output_text(
                "\n".join(
                    [
                        "[foo] bar",
                        # Only the last footer should be respected.
                        f"{MIRROR_FOOTER}: bad-sha1",
                        f"{MIRROR_FOOTER}: sha1",
                    ]
                )
            ),
        )
        + api.release.ref_to_release_version(
            "releases/0.20991231.0.1",
            nesting="resolve release version",
        )
    )
    yield (
        api.test("not_a_mirrored_commit")
        + api.properties(
            InputProperties(
                src_remote="https://fuchsia.googlesource.com/src",
                dest_remote="https://fuchsia.googlesource.com/dest",
            )
        )
        + api.step_data(
            "get commit msg",
            api.raw_io.stream_output_text("[foo] bar"),
        )
    )
    yield (
        api.test("not_a_release_version")
        + api.properties(
            InputProperties(
                src_remote="https://fuchsia.googlesource.com/src",
                dest_remote="https://fuchsia.googlesource.com/dest",
            )
        )
        + api.step_data(
            "get commit msg",
            api.raw_io.stream_output_text(f"[foo] bar\n{MIRROR_FOOTER}: sha1"),
        )
    )
