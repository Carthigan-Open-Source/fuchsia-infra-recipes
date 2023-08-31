# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""
Recipe to autoroll CIPD packages pinned in JSON files, or in cipd.ensure
files.
"""

from PB.infra.roller_metadata import RollerMetadata
from PB.infra.tool_metadata import ToolMetadata
from PB.recipes.fuchsia.cipd_json_roller import InputProperties

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/buildbucket_util",
    "fuchsia/cipd_resolver",
    "fuchsia/cipd_util",
    "fuchsia/ensure_tool",
    "fuchsia/git_checkout",
    "recipe_engine/cipd",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    checkout_root, _ = api.git_checkout(repo=props.remote)

    updated_packages = []
    updated_packages += roll_tool_manifests(api, checkout_root, props)
    updated_packages += roll_ensure_files(api, checkout_root, props)

    for cmd in props.postprocess_commands:
        api.step(
            f"run {cmd.path}",
            [checkout_root.join(cmd.path)] + list(cmd.args),
        )

    commit_message = props.commit_message
    assert commit_message, "commit_message property is required"

    if updated_packages:
        commit_message += "\n\n" + "\n".join(f"- {p}" for p in updated_packages) + "\n"

    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=checkout_root,
        commit_message=commit_message,
    )
    return api.auto_roller.raw_result(change)


# TODO(fxbug.dev/130779): Retire in favor of ensure files.
def roll_tool_manifests(api, checkout_root, props):
    manifest_paths = []
    with api.step.nest("search for tool manifests"):
        for glob in props.manifest_globs:
            manifest_paths += api.file.glob_paths(f"glob `{glob}`", checkout_root, glob)

    updated_packages = []
    # Ensure all manifests match their target ref.
    for manifest_path in manifest_paths:
        # Get relpath with a stripped extension for a unique and valid step
        # name.
        manifest_relpath = api.path.relpath(
            api.path.splitext(manifest_path)[0],
            checkout_root,
        )
        with api.step.nest(f"read {manifest_relpath}") as presentation:
            metadata = api.ensure_tool.get_tool_metadata("tool", manifest_path)
            if metadata.do_not_autoroll:
                presentation.step_text = "autoroll disabled by manifest"
                continue
        target_ref = metadata.target_ref or "latest"
        with api.step.nest(f"ensure {manifest_relpath} is {target_ref}"):
            # Use the tag prefix which is currently in the manifest.
            tag_prefix = metadata.version.split(":", 1)[0]
            current = api.cipd.describe(metadata.path, metadata.version)
            target = api.cipd.describe(metadata.path, target_ref)
            if current.pin.instance_id == target.pin.instance_id:
                # This package is already pinned to the latest available instance,
                # so no need to update it.
                continue
            # Update the manifest to the oldest tag which starts with the tag
            # prefix. Using the oldest tag ensures that consecutive attempts to
            # roll a package to a given instance will yield the same diff even
            # if newer tags are added to the instance between attempts.
            tags = [t for t in target.tags if t.tag.startswith(tag_prefix)]
            oldest_tag = min(tags, key=lambda t: t.registered_ts)

            metadata.version = oldest_tag.tag
            api.ensure_tool.write_tool_metadata(manifest_path, metadata)

            updated_packages.append(metadata.path)

    return updated_packages


def roll_ensure_files(api, checkout_root, props):
    ensure_files = []
    with api.step.nest("search for ensure files"):
        for glob in props.ensure_file_globs:
            ensure_files += api.file.glob_paths(f"glob `{glob}`", checkout_root, glob)

    updated_packages = []
    # Ensure all ensure files match their target ref.
    for ensure_file in ensure_files:
        # Get relpath with a stripped extension for a unique and valid step
        # name.
        ensure_file_relpath = api.path.relpath(
            api.path.splitext(ensure_file)[0],
            checkout_root,
        )
        with api.step.nest(f"read {ensure_file_relpath}") as presentation:
            # Roller metadata must have a specific filename within the ensure
            # file's directory. This can be changed if we decide there is a
            # better naming convention.
            metadata_path = api.path.dirname(ensure_file).join("roller_metadata.json")
            # Do not attempt to roll an ensure file that doesn't specify roller
            # metadata. We may decide at a future point that this should be an
            # opt-out instead of opt-in.
            api.path.mock_add_paths(metadata_path)
            if not api.path.exists(metadata_path):  # pragma: no cover
                continue
            metadata = api.ensure_tool.get_roller_metadata(metadata_path)
            if metadata.do_not_autoroll:
                presentation.step_text = "autoroll disabled by roller metadata"
                continue
        with api.step.nest(f"ensure {ensure_file_relpath} is {metadata.ref}"):
            packages = api.cipd_util.get_packages(
                "get packages",
                ensure_file,
            )
            platforms = api.cipd_util.get_platforms(
                "get platforms",
                ensure_file,
            )
            packages = api.cipd_util.expand_packages_by_platforms(
                packages=packages,
                platforms=platforms,
            )
            candidate_versions = api.cipd_resolver.resolve_common_tags(
                ref=metadata.ref,
                # TODO(fxbug.dev/130779): Add a utility to resolve the tag
                # prefix of the packages in the ensure file, and remove `tag`
                # from the roller metadata.
                tag_name=metadata.tag,
                packages=packages,
            )
            version = candidate_versions[0]
            api.cipd_util.update_packages(
                f"update {ensure_file_relpath}",
                ensure_file=ensure_file,
                packages=packages,
                version=version,
            )
            api.cipd.ensure_file_resolve(ensure_file)
            # TODO(fxbug.dev/130779): Only append updated packages.
            # api.cipd_util.update_packages() doesn't know which packages were
            # updated yet.
            updated_packages += packages

    return updated_packages


def GenTests(api):
    def resolved_tags(step_name, tags):
        return api.step_data(
            f"{step_name}.resolve common tags",
            api.json.output(tags),
        )

    yield (
        api.buildbucket_util.test("successful_roll")
        + api.properties(
            remote="https://example.googlesource.com/foo",
            commit_message="[roll] Update pinned packages",
            manifest_globs=[
                "subdir1/**/manifest.json",
                "subdir2/**/manifest.json",
            ],
            ensure_file_globs=[
                "subdir1/**/cipd.ensure",
                "subdir2/**/cipd.ensure",
            ],
            postprocess_commands=[
                {
                    "path": "scripts/foo.sh",
                    "args": ["-a", "bar"],
                }
            ],
            roll_options=api.auto_roller.Options(
                remote="https://example.googlesource.com/foo",
            ),
        )
        + api.step_data(
            "search for tool manifests.glob `subdir1/**/manifest.json`",
            api.file.glob_paths(
                [
                    "subdir1/a/manifest.json",
                    "subdir1/b/manifest.json",
                ]
            ),
        )
        + api.step_data(
            "search for tool manifests.glob `subdir2/**/manifest.json`",
            api.file.glob_paths(
                [
                    "subdir2/c/manifest.json",
                ]
            ),
        )
        + api.step_data(
            "search for ensure files.glob `subdir1/**/cipd.ensure`",
            api.file.glob_paths(
                [
                    "subdir1/a/cipd.ensure",
                    "subdir1/b/cipd.ensure",
                ]
            ),
        )
        + api.step_data(
            "search for ensure files.glob `subdir2/**/cipd.ensure`",
            api.file.glob_paths(
                [
                    "subdir2/c/cipd.ensure",
                ]
            ),
        )
        # Packages in subdir1/a/manifest should *not* roll.
        + api.step_data(
            "ensure subdir1/a/manifest is latest.cipd describe path/to/tool",
            api.cipd.example_describe(
                package_name="path/to/tool",
                version="version:pinned-version",
                test_data_tags=["version:pinned-version"],
            ),
        )
        + api.step_data(
            "ensure subdir1/a/manifest is latest.cipd describe path/to/tool (2)",
            api.cipd.example_describe(
                package_name="path/to/tool",
                version="version:pinned-version",
                test_data_tags=["version:pinned-version"],
            ),
        )
        + api.cipd_util.get_packages(
            "ensure subdir1/a/cipd is latest.get packages",
            ["path/to/tool"],
        )
        + resolved_tags(
            "ensure subdir1/a/cipd is latest",
            ["version:pinned-version"],
        )
        # Packages in subdir1/b/manifest *should* roll.
        + api.step_data(
            "ensure subdir1/b/manifest is latest.cipd describe path/to/tool",
            api.cipd.example_describe(
                package_name="path/to/tool",
                version="version:pinned-version",
                test_data_tags=["version:pinned-version"],
            ),
        )
        + api.step_data(
            "ensure subdir1/b/manifest is latest.cipd describe path/to/tool (2)",
            api.cipd.example_describe(
                package_name="path/to/tool",
                version="version:new-version-to-pin",
                test_data_tags=["version:new-version-to-pin"],
            ),
        )
        + api.cipd_util.get_packages(
            "ensure subdir1/b/cipd is latest.get packages",
            ["path/to/tool"],
        )
        + resolved_tags(
            "ensure subdir1/b/cipd is latest",
            ["version:new-version-to-pin"],
        )
        # Rolling is disabled for the package in subdir2/c/manifest.
        + api.step_data(
            "read subdir2/c/manifest.read manifest",
            api.file.read_proto(
                ToolMetadata(
                    path="path/to/foo",
                    version="version:pinned-version",
                    do_not_autoroll=True,
                ),
            ),
        )
        + api.step_data(
            "read subdir2/c/cipd.read roller metadata",
            api.file.read_proto(
                RollerMetadata(
                    ref="latest",
                    do_not_autoroll=True,
                    tag="version",
                ),
            ),
        )
        + api.auto_roller.success()
    )
