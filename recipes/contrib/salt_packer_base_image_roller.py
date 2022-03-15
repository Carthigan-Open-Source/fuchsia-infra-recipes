# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""
Recipe to roll base/source_images for Packer.
"""

from recipe_engine.recipe_api import Property

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/buildbucket_util",
    "fuchsia/gcloud",
    "fuchsia/gerrit",
    "fuchsia/git",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = {
    "repo": Property(kind=str, help="Salt repository to checkout."),
    "project": Property(kind=str, help="Google cloud project to use."),
    "dry_run": Property(
        kind=bool, help="Exit early instead of committing a change.", default=True
    ),
}

FAMILY_TO_PROJECT = {
    "debian-9": "debian-cloud",
    "debian-11": "debian-cloud",
    "windows-2019-for-containers": "windows-cloud",
}


def RunSteps(api, repo, dry_run):
    salt_path, revision = api.git.checkout_from_build_input(repo)

    # Get a short revision, image names must be < 64 characters
    with api.context(cwd=salt_path):
        revision = api.git(
            "git rev-parse",
            "rev-parse",
            "--short",
            revision,
            stdout=api.raw_io.output_text(),
        ).stdout.rstrip()

    json_path = salt_path.join("starlark", "packer-source-image.json")

    source_image = api.file.read_json(
        name="load packer source image json", source=json_path
    )

    commit_message = "Rolling Salt Packer Base Images:\n\n"
    for family, old_image in source_image.items():
        project = FAMILY_TO_PROJECT[family]
        result = api.gcloud(
            "compute",
            "images",
            "describe-from-family",
            "{}".format(family),
            "--project={}".format(project),
            "--format=json",
            ok_ret="any",
            stdout=api.json.output(),
            step_name="get latest image for {}/{}".format(project, family),
        )
        if result.retcode != 0 or "name" not in result.stdout:
            raise api.step.StepFailure("Unable to find image for {}".format(family))
        new_image = result.stdout["name"]
        if old_image != new_image:
            commit_message += "{}: {} -> {}\n".format(family, old_image, new_image)
            source_image[family] = new_image

    api.file.write_json(
        name="update packer source image template",
        dest=json_path,
        data=source_image,
        indent=4,
    )

    env = {
        # Disable update checks.
        "CHECKPOINT_DISABLE": "1",
        # Enable verbose logging.
        "PACKER_LOG": "1",
        # Disable color in logging.
        "PACKER_NO_COLOR": "1",
    }

    api.auto_roller.attempt_roll(
        gerrit_host=api.gerrit.host_from_remote_url(repo),
        gerrit_project=api.gerrit.project_from_remote_url(repo),
        repo_dir=salt_path,
        commit_message=commit_message,
        dry_run=dry_run,
    )


def GenTests(api):
    repo = "https://fuchsia.googlesource.com/infra/salt"
    yield (
        api.buildbucket_util.test("update", git_repo=repo)
        + api.properties(repo=repo, dry_run=False)
        + api.step_data(
            "load packer source image json",
            api.file.read_json(json_content={"debian-9": "old"}),
        )
        + api.step_data(
            "get latest image for debian-cloud/debian-9",
            stdout=api.json.output({"name": "new"}),
            retcode=0,
        )
        + api.auto_roller.success()
    )

    yield (
        api.buildbucket_util.test("get_latest_failure", status="failure", git_repo=repo)
        + api.properties(repo=repo, dry_run=False)
        + api.step_data(
            "load packer source image json",
            api.file.read_json(json_content={"debian-9": "old"}),
        )
        + api.step_data(
            "get latest image for debian-cloud/debian-9",
            stdout=api.json.output({}),
            retcode=1,
        )
    )
