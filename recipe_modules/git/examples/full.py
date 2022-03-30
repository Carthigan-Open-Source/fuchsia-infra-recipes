# Copyright 2013 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/git",
    "fuchsia/status_check",
    "recipe_engine/assertions",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
    "recipe_engine/time",
]

PROPERTIES = {
    "path": Property(
        kind=str, help="Directory to clone into, relative to start_dir", default=None
    ),
    "branch": Property(kind=str, help="Git branch", default=None),
    "revision": Property(kind=str, help="Revision", default=None),
    "remote": Property(kind=str, help="Remote manifest repository", default=None),
    "checkout_file": Property(
        kind=str, help="Optional single file to checkout", default=None
    ),
    "cache": Property(
        kind=bool, help="Whether to use the reference cache", default=None
    ),
    "snap_ref": Property(kind=str, help="Commit hash ref to snap to", default=None),
    "snap_path": Property(
        kind=str,
        help="Directory to checkout snap in, relative to start_dir",
        default=None,
    ),
    "depth": Property(kind=int, help="Depth of checkout", default=None),
}

URL = "https://fuchsia.googlesource.com/fuchsia"


def RunSteps(
    api,
    path,
    branch,
    revision,
    remote,
    checkout_file,
    cache,
    snap_ref,
    snap_path,
    depth,
):
    absolute_path = api.path["start_dir"].join(path) if path else None

    checkout_kwargs = dict(
        path=absolute_path,
        recursive=True,
        submodules=True,
        submodule_force=True,
        remote=remote,
        checkout_file=checkout_file,
        cache=cache,
        depth=depth,
    )
    api.git.checkout_from_build_input(URL, rebase_merges=True, **checkout_kwargs)
    api.git.checkout(URL + ".git", ref=revision, **checkout_kwargs)
    # Checkouts should not be allowed to be rooted in start_dir.
    with api.assertions.assertRaises(ValueError):
        api.git.checkout(URL, path=api.path["start_dir"])
    api.git.fetch(URL + ".git", refspec=revision, recurse_submodules=False)
    api.git.fetch(all_remotes=True)

    root_dir = absolute_path or api.path["start_dir"].join("fuchsia")

    with api.context(cwd=root_dir):
        api.git.get_hash()
        api.git.get_remote_url("origin")
        api.git.get_timestamp()
        api.git.get_commit_message()
        api.git.get_commit_message(oneline=True)
        api.git.get_changed_files(
            test_data=["foo.bar", "bar.foo"], deleted=False, ignore_submodules=True
        )

        # You can invoke arbitrary command on api.git.
        api.git("git status", "status", config={"foo": "bar"})

        # List branches.
        api.git.branch(contains="foo")
        api.git.branch(step_name="git branch remotes", contains="foo", remotes=True)

        # You can use api.git.rebase to rebase the current branch onto another one
        api.git.rebase("origin/main")

        # You can use api.git.describe to describe a commit by its tag(s).
        api.git.describe(commit="foo", tags=True, contains=True)

        # You can also specify your expected number of tags.
        api.git.describe(commit="foo", tags=True, contains=True, expected_num=2)
        try:
            api.git.describe(commit="foo", tags=True, contains=True, expected_num=1)
        except api.step.StepFailure:
            pass

        # Get default remote branch and branch head.
        remote_branch = api.git.get_default_remote_branch(url=URL)
        remote_branch = remote_branch.replace("refs/heads/", "")
        api.git.get_remote_branch_head(url=URL, branch=remote_branch)

        # Get all remote branch heads.
        api.git.get_all_remote_branch_heads(url=URL)

        # Get remote tag commit if it exists.
        api.git.get_remote_tag(url=URL, tag="testtag")

        # Add a new file.
        api.file.write_text(
            "drop file", root_dir.join("time.txt"), str(api.time.time())
        )
        api.git.add(pathspec=root_dir.join("time.txt"), only_tracked=True)

        # Add with options.
        api.git.add(add_all=True, intent_to_add=True, force=True)

        # Show files.
        api.git.ls_files(
            modified=True,
            deleted=True,
            others=True,
            exclude_standard=True,
            line_termination=True,
            file="*.txt",
        )

        # Update specified submodules.
        api.git.update_submodule(paths=["a", "b", "c"], recursive=False)

        # Update all submodules recursively.
        api.git.update_submodule(recursive=True)

        # Commit the change
        api.git.commit("example change 1")

        # Commit the change with the file named explicitly
        api.git.commit("example change 2", files=[root_dir.join("time.txt")])

        # Commit the change with all tracked files
        api.git.commit("example change 3", all_tracked=True)

        # Commit the change with all tracked and untracked files
        api.git.commit("example change 4", all_files=True)

        # Amend the change
        api.git.commit("example change 4 (amended)", amend=True)

        # Amend the change with no edit
        api.git.commit(no_edit=True, amend=True)

        # Commit the change, overriding the committer
        api.git.commit(
            "example change 5",
            author_override={"name": "foo", "email": "bar@example.com"},
            allow_empty=True,
        )

        # Get author name of the commit
        api.git.get_author_name(commit="abcde")

        # Get author email of the commit
        api.git.get_author_email(commit="abcde")

        # check if commit_1 is ancestor of commit_2
        api.git.is_ancestor(commit_1="abcdef", commit_2="ghjklm")

        # Check if commit_1 is ancestor of the current HEAD.
        api.git.is_ancestor(commit_1="abcdef")

        # Tag the commit.
        api.git.tag("v1.0.0")

        # Cherry-pick a commit.
        api.git.cherry_pick("abcdef", strategy_option="theirs")

        # Cherry-pick the input Gerrit change.
        if api.buildbucket.build.input.gerrit_changes:
            api.git.cherry_pick_cl(api.buildbucket.build.input.gerrit_changes[0])

        # Revert the commit.
        api.git.revert("abcdef", strategy_option="ours")

        patch_file = api.path["tmp_base"].join("git.patch")
        # Take the diff.
        api.git.diff()

        # Take the diff between the last 2 commits with extra options.
        api.git.diff(
            ref_base="HEAD^",
            ref="HEAD",
            patch_file=patch_file,
            unified=5,
            cached=True,
            exit_code=True,
        )

        # Do a raw checkout.
        api.git.raw_checkout(ref="HEAD", directory=root_dir)

        # Compute object ID.
        api.git.hash_object("foo")

        # Get status of the working directory and the staging area.
        api.git.status()

        # Get log.
        api.git.log(directory="foo/bar", fmt="%H")

        # Apply a patch.
        api.git.apply(patch=patch_file)

        # Dryrun a push.
        api.git.push("HEAD:refs/for/main", dryrun=True)

        # Push it for review with an option
        api.git.push("HEAD:refs/for/main", options=["nokeycheck"])

        # Atomically push multiple refs.
        api.git.push(["HEAD:refs/heads/main", "refs/tags/foo"], atomic=True)

        api.git.config_remove_section(section="feature.experimental")

        # Count the number of revisions between two arbitrary revisions.
        api.git.rev_list_count("foo", "bar", test_data="4")

        # Count the number of revisions to an arbitrary revision.
        api.git.rev_list_count("foo", test_data="1")

        with api.step.nest("remotes") as pres:
            for rem in api.git.get_remotes():
                pres.links[rem.name] = rem.url

    assert api.git.read_commit_footer("Foo\n\nBar: Iabc", "Bar") == "Iabc"
    assert api.git.read_commit_footer("Foo\n\nBar: 123", "No-Such-Footer") is None

    if snap_ref:
        # Snap branch to snap ref.
        api.git.snap_branch(
            snap_ref=snap_ref,
            branch=branch,
            message="example snap",
            path=api.path["start_dir"].join(snap_path) if snap_path else None,
            push=True,
        )


def GenTests(api):
    yield api.status_check.test("basic") + api.git.get_changed_files(
        "git diff-tree", ["foo.txt"]
    ) + api.git.rev_parse("git rev-parse", "foo")
    yield api.status_check.test("basic_ci") + api.buildbucket.ci_build(
        git_repo=URL
    ) + api.git.branch("git branch", ["a", "b"]) + api.git.branch(
        "git branch remotes", ["c", "d"], remotes=True
    )
    yield api.status_check.test("basic_cq") + api.buildbucket.try_build(git_repo=URL)
    yield api.status_check.test("basic_path") + api.properties(path="foo")
    yield api.status_check.test("basic_ref") + api.properties(revision="refs/foo/bar")
    yield api.status_check.test("basic_branch") + api.properties(
        revision="refs/heads/testing"
    ) + api.git.get_remote_branch_head(
        "git ls-remote", "foobar"
    ) + api.git.get_all_remote_branch_heads(
        "git ls-remote",
        {
            "refs/heads/main": "123",
            "refs/heads/extra_branch": "456",
        },
    )
    yield api.status_check.test("basic_hash") + api.properties(
        revision="abcdef0123456789abcdef0123456789abcdef01"
    )
    yield api.status_check.test("basic_file") + api.properties(
        checkout_file="README.md"
    )
    yield api.status_check.test("basic_cache") + api.properties(cache=True)
    yield api.status_check.test("basic_ref_cache") + api.properties(
        revision="refs/foo/bar", cache=True
    )
    yield api.status_check.test("basic_branch_cache") + api.properties(
        revision="refs/heads/testing", cache=True
    )
    yield api.status_check.test("basic_hash_cache") + api.properties(
        revision="abcdef0123456789abcdef0123456789abcdef01", cache=True
    )
    yield api.status_check.test("basic_depth_cache") + api.properties(
        depth=10, cache=True
    )
    yield (
        api.status_check.test("cache_failure", status="infra_failure")
        + api.properties(cache=True)
        + api.step_data("checkout.cache.git fetch", retcode=1)
    )
    yield api.status_check.test("snap") + api.properties(
        snap_ref="5n4p",
        branch="snap_branch",
    )
    yield api.status_check.test("snap_path") + api.properties(
        snap_ref="5n4p",
        branch="snap_branch",
        snap_path="snap_workdir",
    )
    yield api.status_check.test("snap_to_same_ref") + api.properties(
        snap_ref="deadbeef",
        branch="snap_branch",
    )
