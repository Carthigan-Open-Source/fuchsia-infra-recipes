# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/git",
    "fuchsia/git_checkout",
    "recipe_engine/assertions",
    "recipe_engine/path",
    "recipe_engine/properties",
]

REMOTE = "https://foo.googlesource.com/foo"

PROPERTIES = {
    "ignore_build_input": Property(default=False),
    "use_packfiles": Property(default=True),
}


def RunSteps(api, ignore_build_input, use_packfiles):
    api.git_checkout(
        REMOTE,
        ignore_build_input=ignore_build_input,
        use_packfiles=use_packfiles,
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
        ignore_build_input=ignore_build_input,
        use_packfiles=use_packfiles,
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


def GenTests(api):
    gitmodule_test_data = (
        api.git.list_submodules(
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
        )
        + api.path.files_exist(
            api.path.start_dir / "foo-foo" / ".gitmodules",
        )
    )
    yield api.buildbucket_util.test("ci", git_repo=REMOTE) + gitmodule_test_data
    yield api.buildbucket_util.test("try", git_repo=REMOTE, tryjob=True)
    yield api.test("no_build_input") + api.properties(use_packfiles=False)
    yield api.test("ignore_build_input") + api.properties(ignore_build_input=True)
