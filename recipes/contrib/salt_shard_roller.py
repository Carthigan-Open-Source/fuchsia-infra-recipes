# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""
Recipe to roll the salt master version of a shard in shard-versions.json.
"""

from PB.recipes.fuchsia.contrib.salt_shard_roller import InputProperties

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/buildbucket_util",
    "fuchsia/git",
    "fuchsia/git_checkout",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = InputProperties
COMMIT_MSG_PREFIX = "[salt-shard-roller]"


def RunSteps(api, props):
    salt_path, revision = api.git_checkout(props.repo)

    with api.context(cwd=salt_path):
        commit_message = api.git.log(
            "git log for messsage",
            depth=1,
            fmt="%B",
        ).stdout.rstrip()
    if commit_message.startswith(COMMIT_MSG_PREFIX):
        return
    with api.context(cwd=salt_path):
        commit_date = (
            api.git.log(
                "git log for date",
                depth=1,
                fmt="%cs",
            )
            .stdout.rstrip()
            .replace("-", "")
        )
    json_path = salt_path.join("starlark", "shard-versions.json")
    shard_version_json = api.file.read_json(
        name="load shard-versions.json", source=json_path
    )
    shard_version = shard_version_json[props.shard]
    shard_version["date"] = commit_date
    old_revision = shard_version["revision"]
    shard_version["revision"] = revision
    api.file.write_json(
        name="update shard-versions.json",
        dest=json_path,
        data=shard_version_json,
        indent=4,
    )
    api.step("regen starlark", [salt_path.join("gen.sh")])
    api.git.add(pathspec=salt_path)
    commit_message = f"{COMMIT_MSG_PREFIX} Roll {props.shard} shard from {old_revision} to {revision}"
    api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=salt_path,
        commit_message=commit_message,
    )


def GenTests(api):
    repo = "https://fuchsia.googlesource.com/infra/salt"
    shard = "dev"
    roll_options = api.auto_roller.Options(remote=repo, dry_run=False)
    yield (
        api.buildbucket_util.test("update", git_repo=repo)
        + api.properties(repo=repo, shard=shard, roll_options=roll_options)
        + api.step_data(
            "git log for messsage",
            api.raw_io.stream_output_text("[salt] Regular commit"),
        )
        + api.step_data("git log for date", api.raw_io.stream_output_text("2001-01-01"))
        + api.step_data(
            "load shard-versions.json",
            api.file.read_json(
                json_content={"dev": {"date": "20010101", "revision": "foo"}}
            ),
        )
        + api.auto_roller.success()
    )
    yield (
        api.buildbucket_util.test("skip", git_repo=repo)
        + api.properties(repo=repo, shard=shard, roll_options=roll_options)
        + api.step_data(
            "git log for messsage",
            api.raw_io.stream_output_text(f"{COMMIT_MSG_PREFIX} foo"),
        )
    )
