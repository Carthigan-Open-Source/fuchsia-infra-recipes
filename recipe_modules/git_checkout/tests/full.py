# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.git_checkout.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    git as git_module,
    git_checkout as git_checkout_module,
)
from RECIPE_MODULES.recipe_engine import (
    assertions as assertions_module,
    path as path_module,
    properties as properties_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    assertions: assertions_module.API
    git_checkout: git_checkout_module.API
    path: path_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    git: git_module.TEST_API
    path: path_module.TEST_API
    properties: properties_module.TEST_API


REMOTE = "https://foo.googlesource.com/foo"

INLINE_PROPERTIES_PROTO = """
message InputProperties {
    bool ignore_build_input = 1;
    bool no_packfiles = 2;
    int32 depth = 3;
    string fallback_ref = 4;
    bool expect_shallow_cache_error = 5;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    if props.expect_shallow_cache_error:
        # Shallow checkouts cannot be combined with caching (alternates does not
        # share .git/shallow).
        with api.assertions.assertRaises(ValueError):
            api.git_checkout(REMOTE, depth=1, cache=True)
        return

    use_packfiles = not props.no_packfiles
    depth = props.depth or None
    fallback_ref = props.fallback_ref or None
    api.git_checkout(
        REMOTE,
        fallback_ref=fallback_ref,
        ignore_build_input=props.ignore_build_input,
        use_packfiles=use_packfiles,
        cache=depth is None,
        depth=depth,
        recursive=True,
        submodules=True,
        submodule_force=True,
        insteadof={
            "https://foo.googlesource.com/foo": "https://foo.googlesource.com/bar",
        },
        excluded_submodules=["bar"],
    )

    api.git_checkout(
        REMOTE,
        ignore_build_input=props.ignore_build_input,
        use_packfiles=use_packfiles,
        cache=depth is None,
        depth=depth,
        recursive=True,
        submodules=True,
        submodule_force=True,
        insteadof={
            "https://foo.googlesource.com/foo": "https://foo.googlesource.com/bar",
            "https://github.com/rust-lang/nomicon.git": "https://foo.googlesource.com/bar",
        },
        use_submodule_cache=True,
    )

    # Checkouts should not be allowed to be rooted in start_dir.
    with api.assertions.assertRaises(ValueError):
        api.git_checkout(REMOTE, path=api.path.start_dir)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    gitmodule_test_data = api.git.list_submodules(
        step_name="checkout (2).submodule.list submodules",
        submodules="""submodule.src/doc/nomicon.path=src/doc/nomicon
submodule.src/doc/nomicon.url=https://github.com/rust-lang/nomicon.git
submodule.src/doc/nomicon.shallow=true
submodule.src/tools/cargo.path=src/tools/cargo
submodule.src/tools/cargo.url=https://github.com/rust-lang/cargo.git
submodule.src/tools/cargo.shallow=true
submodule.src/doc/reference.path=src/doc/reference
submodule.src/doc/reference.url=https://github.com/rust-lang/reference.git
submodule.src/doc/reference.shallow=true
""",
    ) + api.path.files_exist(
        api.path.start_dir / "foo-foo" / ".gitmodules",
    )
    yield api.buildbucket_util.test("ci", git_repo=REMOTE) + gitmodule_test_data
    yield (
        api.buildbucket_util.test(
            "ci_ref_only",
            git_repo=REMOTE,
            git_ref="refs/heads/foo",
            revision="",
        )
        + api.post_check(
            post_process.StepCommandContains,
            "checkout.git fetch",
            ["origin", "foo"],
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield api.buildbucket_util.test("try", git_repo=REMOTE, tryjob=True)
    # b/587075866: a shallow CL checkout disables the git cache, fetches the
    # base branch and the CL into the checkout, and rebases onto the base.
    yield (
        api.buildbucket_util.test("try_shallow", git_repo=REMOTE, tryjob=True)
        + api.properties(InputProperties(depth=1))
        + api.git.rev_parse("checkout.fetch refs/heads/main.git rev-parse", "b" * 40)
        + api.post_check(post_process.DoesNotRun, "checkout.cache")
        + api.post_check(
            post_process.StepCommandContains,
            "checkout.fetch refs/heads/main.git fetch",
            ["main", "--depth", "1"],
        )
        + api.post_check(
            post_process.MustRunInOrder,
            "checkout.fetch refs/heads/main.git rev-parse",
            "checkout.git fetch",
            "checkout.git rebase",
        )
        + api.post_check(
            post_process.StepCommandContains, "checkout.git rebase", ["b" * 40]
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield api.test("no_build_input") + api.properties(
        InputProperties(no_packfiles=True)
    )
    yield api.test("ignore_build_input") + api.properties(
        InputProperties(ignore_build_input=True)
    )
    # The CL path no longer sends refs/heads/... through _checkout's ref
    # handling, so cover the prefix stripping directly.
    yield (
        api.test("fallback_ref_heads")
        + api.properties(InputProperties(fallback_ref="refs/heads/foo"))
        + api.post_check(
            post_process.StepCommandContains,
            "checkout.git fetch",
            ["origin", "foo"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test cache unshallowing (shallow cache file exists)
    yield (
        api.buildbucket_util.test("unshallow_cache", git_repo=REMOTE)
        + api.path.files_exist(
            api.path.cache_dir / "git" / "foo.googlesource.com-foo" / "shallow"
        )
    )
    yield (
        api.test("shallow_cache_error")
        + api.properties(InputProperties(expect_shallow_cache_error=True))
        + api.post_check(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )
