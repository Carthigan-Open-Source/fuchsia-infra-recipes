# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Update submodules in a Git repository."""

from urllib.parse import urlparse

from PB.recipes.fuchsia.submodule_roller import InputProperties

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/buildbucket_util",
    "fuchsia/git",
    "fuchsia/git_checkout",
    "fuchsia/git_roll_util",
    "fuchsia/gitiles",
    "recipe_engine/context",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    checkout_dir, _ = api.git_checkout(
        props.remote,
        # No need to actually check out all the submodules, we're just going to
        # update their pinned versions.
        submodules=False,
    )

    with api.context(cwd=checkout_dir):
        api.git.submodule_update(
            paths=props.submodule_paths,
            # We don't initialize submodules during the checkout. `git
            # submodule update` doesn't work on uninitialized submodules, so we
            # have to initialize the submodules that we're rolling.
            init=True,
            # remote=True causes the submodules to be updated to HEAD. We only want to do that
            # if rolling multiple submodules; if rolling one submodule, we'll update it to a
            # specific new revision later using `git checkout`.
            remote=len(props.submodule_paths) > 1,
        )

    # Determine submodule remote url
    submodule_remote = None
    with api.context(cwd=checkout_dir):
        if props.submodule_paths:
            submodule_dict = api.git.list_submodules()
            for _, info in submodule_dict.items():
                if info.get("path") == props.submodule_paths[0]:
                    submodule_remote = info.get("url")
    assert submodule_remote, "failed to determine submodule url"

    new_rev = api.git_roll_util.resolve_new_revision(
        repo=submodule_remote, default_ref=props.default_ref
    )
    assert new_rev, "failed to resolve commit to roll"

    author_override = None
    if len(props.submodule_paths) == 1:
        # Determine old revision for given submodule using git submodule status
        with api.context(cwd=checkout_dir):
            submodules = api.git.submodule_status()
            old_rev = None
            for submodule in submodules:
                # Strip any leading special characters or white spaces.
                submodule = submodule.lstrip("+- ")
                if props.submodule_paths[0] == submodule.split(" ")[1]:
                    old_rev = submodule.split(" ")[0]
                    break
            assert old_rev, "failed to resolve old commit"

        if old_rev == new_rev:
            api.step.empty("nothing to roll", step_text="detected noop roll")
            return api.auto_roller.nothing_to_roll()

        with api.context(cwd=checkout_dir / props.submodule_paths[0]):
            api.git.fetch("origin", refspec=new_rev)
            api.git.raw_checkout(ref="FETCH_HEAD")

        host = urlparse(props.remote).netloc
        commit_message, author_override = (
            api.git_roll_util.get_commit_message_and_author(
                repo_url=submodule_remote,
                repo_short_name=props.submodule_paths[0],
                old_rev=old_rev,
                new_rev=new_rev,
                gerrit_host=host,
                send_comment=props.send_comment,
            )
        )
    else:
        commit_message = "[roll] Update submodules"  # pragma nocover

    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=checkout_dir,
        commit_message=commit_message,
        author_override=author_override,
    )
    return api.auto_roller.raw_result(change)


def GenTests(api):

    def properties(**kwargs):
        props = {
            "submodule_paths": ["a", "b", "c/d", "e"],
            "remote": "https://fuchsia.googlesource.com/integration",
            "default_ref": "refs/heads/main",
            "roll_options": {
                "remote": "https://fuchsia.googlesource.com/integration",
            },
        }
        props.update(kwargs)
        return api.properties(**props)

    yield api.buildbucket_util.test(
        "roll", builder="submodule-roller"
    ) + api.git.list_submodules(
        "list submodules",
        "\n".join(
            [
                "submodule.foo/bar.url=https://fuchsia.googlesource.com/foo/bar",
                "submodule.foo/bar.path=foo/bar",
            ]
        ),
    ) + api.git.submodule_status(
        "git submodule status",
        "2d214e84bbfdc9338ead4790ae15145d013976fa foo/bar (remotes/origin/head)",
    ) + api.gitiles.log(
        "log", "A"
    ) + api.auto_roller.success() + properties(
        submodule_paths=["foo/bar"]
    )

    yield api.buildbucket_util.test(
        "one_submodule", builder="submodule-roller"
    ) + api.git.list_submodules(
        "list submodules",
        "\n".join(
            [
                "submodule.foo/bar.url=https://fuchsia.googlesource.com/foo/bar",
                "submodule.foo/bar.path=foo/bar",
            ]
        ),
    ) + api.git.submodule_status(
        "git submodule status",
        "2d214e84bbfdc9338ead4790ae15145d013976fa foo/bar (remotes/origin/head)",
    ) + api.gitiles.log(
        "log", "A"
    ) + api.auto_roller.success() + properties(
        submodule_paths=["foo/bar"]
    )

    yield api.buildbucket_util.test(
        "noop_roll", builder="submodule-roller"
    ) + api.git.list_submodules(
        "list submodules",
        "\n".join(
            [
                "submodule.foo/bar.url=https://fuchsia.googlesource.com/foo/bar",
                "submodule.foo/bar.path=foo/bar",
            ]
        ),
    ) + api.git.get_remote_branch_head(
        "git ls-remote", "2d214e84bbfdc9338ead4790ae15145d013976fa"
    ) + api.git.submodule_status(
        "git submodule status",
        "2d214e84bbfdc9338ead4790ae15145d013976fa foo/bar (remotes/origin/head)",
    ) + properties(
        submodule_paths=["foo/bar"]
    )
