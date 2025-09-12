# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Downloads Android artifacts from go/ab then uploads to CIPD."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from recipe_engine import config_types

from PB.go.chromium.org.luci.buildbucket.proto import common
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.contrib.android_artifact_downloader import InputProperties

DEPS = [
    "fuchsia/artifact_versioning",
    "fuchsia/buildbucket_util",
    "fuchsia/cas_util",
    "fuchsia/cipd_ensure",
    "fuchsia/cipd_util",
    "fuchsia/git_checkout",
    "fuchsia/python3",
    "recipe_engine/archive",
    "recipe_engine/cipd",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

# Service account used to obtain OAuth for accessing Android build service.
# We use LUCI Auth Impersonation go/luci-authorization#service-accounts-impersonation
# to get authentication for accessing Android build API. This allows us to keep
# separate Cloud projects for using different Google Cloud APIs.
SERVICE_ACCOUNT = (
    "aemu-artifact-mover@fuchsia-cloud-api-for-test.iam.gserviceaccount.com"
)

# Auth scope used with luci-auth. Note that we need the additional scope
# "https://www.googleapis.com/auth/androidbuild.internal" in order to access
# Android build service.
SCOPES = [
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/firebase",
    "https://www.googleapis.com/auth/gerritcodereview",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/androidbuild.internal",
]

PROPERTIES = InputProperties

# Reusable test data for an Android project name
TEST_PROJECT = "myproject"


@dataclass
class Project:
    """An project in a given Android checkout."""

    repository: str
    revision: str
    checkout: config_types.Path


def RunSteps(api, props):
    """Checks latest available build from the target branch containing all
    targets, then build and upload cipd packages if they don't already exist
    for that build id.
    """

    # The android_downloader tool doesn't expect all of the artifact metadata,
    # so this formats them into a dict<string><array<string>> for consumption.
    ad_artifacts = defaultdict(list)
    for artifact_spec in props.artifact_specs:
        # The paths of source artifacts lie within the checkout, so skip those
        # as artifact paths to be downloaded, but include the (templated)
        # manifest names that we'll need to check those out.
        #
        # We'll only actually parse the first manifest one we come across in the
        # processing of source artifacts as they are all the same. However, we
        # don't assume the order of that processing so just ensure they are
        # downloaded for any target that specifies a source artifact.
        if artifact_spec.HasField("source"):
            ad_artifacts[artifact_spec.target] += ["manifest_{bid}.xml"]
        else:
            ad_artifacts[artifact_spec.target] += [artifact_spec.file_path]

    luci_auth = api.cipd_ensure(
        api.resource("luci_auth/cipd.ensure"),
        "infra/tools/luci-auth/${platform}",
    )
    ab_downloader = api.cipd_ensure(
        api.resource("android_downloader/cipd.ensure"),
        "turquoise_internal/infra/android-build-downloader/${platform}",
    )

    # Check the latest Android BuildID (bid) from go/ab that contains all
    # targets.
    bid = find_bid(api, ad_artifacts, props.git_branch, luci_auth, ab_downloader)

    cipd_tag = str(bid)
    if props.patch_version:
        cipd_tag = f"{props.patch_version}@{cipd_tag}"

    all_cipd_packages = sorted({spec.cipd_path for spec in props.artifact_specs})

    if not props.dry_run:
        # Search CIPD packages to see if we've built for this bid already.
        found_build = check_if_build_exists(api, cipd_tag, all_cipd_packages)
        if found_build:
            return RawResult(
                status=common.SUCCESS,
                summary_markdown=f"found builds for bid:{cipd_tag}, exiting early.",
            )

    # Download all artifacts from the build.
    download_root = api.path.mkdtemp(bid)
    args = [
        luci_auth,
        "context",
        "-scopes",
        " ".join(SCOPES),
        "-act-as-service-account",
        SERVICE_ACCOUNT,
        "--",
        ab_downloader,
        "-bid",
        bid,
        "-output",
        download_root,
        "-branch",
        props.git_branch,
    ]

    for target, paths in ad_artifacts.items():
        for path in paths:
            args.extend(["-artifact", f"{target},{path}"])

    api.step(f"download artifacts from branch: {props.git_branch} bid: {bid}", args)

    # Apply transformations to downloaded artifacts to shape them for upload
    # to CIPD.
    pkg_to_path = {
        pkg: api.path.mkdtemp(pkg.replace("/", "-")) for pkg in all_cipd_packages
    }

    apply_transformations(api, props.artifact_specs, bid, download_root, pkg_to_path)

    upload_service = "cas" if props.dry_run else "cipd"
    with api.step.nest(f"upload packages to {upload_service}"):
        for pkg, path in pkg_to_path.items():
            if props.dry_run:
                api.cas_util.upload(path, step_name=pkg)
            else:
                artifact = api.artifact_versioning.get_artifact_metadata(path)
                search_tags = {"bid": cipd_tag}
                if artifact:
                    search_tags["version"] = artifact.version
                api.cipd_util.upload_package(
                    pkg_name=pkg,
                    pkg_root=path,
                    install_mode="copy",
                    search_tag=search_tags,
                    step_name=pkg,
                )

    return RawResult(
        status=common.SUCCESS,
        summary_markdown=f"successfully uploaded packages to {upload_service}: {all_cipd_packages}.",
    )


def find_bid(api, artifacts, branch, luci_auth, ab_downloader):
    with api.step.nest("find latest build containing all artifacts"):
        args = [
            luci_auth,
            "context",
            "-scopes",
            " ".join(SCOPES),
            "-act-as-service-account",
            SERVICE_ACCOUNT,
            "--",
            ab_downloader,
            "-find_bid",
            "-branch",
            branch,
        ]

        for target, paths in artifacts.items():
            for path in paths:
                args.extend(["-artifact", f"{target},{path}"])

        step = api.step(
            f"get latest bid from Android build for {branch}",
            args,
            stdout=api.raw_io.output_text(),
            step_test_data=lambda: api.raw_io.test_api.stream_output_text("1234567"),
        )
        bid = step.stdout.strip()

        # TODO(fxb/125660): move error handling to android_downloader.
        error_msg = None
        if not bid:
            error_msg = "android_downloader did not find a build id to download"
        elif not bid.isdigit():
            error_msg = f"android_downloader returned a non-numerical bid: {bid}"
        if error_msg:
            step.presentation.status = api.step.EXCEPTION
            raise api.step.InfraFailure(error_msg)

        return bid


def check_if_build_exists(api, cipd_tag, cipd_pkg_paths):
    with api.step.nest("check if CIPD packages already exist for this bid"):
        for path in cipd_pkg_paths:
            found_pkgs = api.cipd.search(
                package_name=path,
                tag=f"bid:{cipd_tag}",
                test_instances=None,
            )
            if not found_pkgs:
                return False
        return True


def apply_transformations(api, artifacts, bid, download_root, pkg_to_path):
    # TODO(fxb/125660): move transformations to android_downloader.
    """Apply transformations to files to make them suitable for the package.
    This currently supports a minimum set of exclusive transformations:
    extract - unpack from a compressed file
    make_executable - chmod +x
    """
    # We maintain a map of project name to Project object. These can be parsed
    # any target.
    projects: dict[str, Project] = {}
    with api.step.nest("apply transformations to downloaded files"):
        for artifact in artifacts:
            # Populate the placeholder {bid} with the actual bid.
            fp = artifact.file_path.replace("{bid}", str(bid))
            artifact_dir = download_root / artifact.target
            file_src = artifact_dir / fp

            if artifact.HasField("archive"):
                ext_root = api.path.mkdtemp(f"{artifact.target}_{fp}")

                api.archive.extract(
                    f"extract {fp}",
                    archive_file=file_src,
                    output=ext_root,
                    include_files=artifact.archive.files,
                )

                if artifact.archive.root:
                    ext_root = api.path.abs_to_path(
                        api.path.abspath(ext_root / artifact.archive.root)
                    )

                with api.step.nest(
                    f"move contents of {ext_root} to {artifact.cipd_path} package"
                ):
                    for f in api.file.listdir(
                        f"list files in {ext_root}",
                        ext_root,
                        test_data=["foo", "bin/bar", "baz.zip"],
                    ):
                        api.file.move(
                            f"move {f} to {artifact.cipd_path} package",
                            f,
                            pkg_to_path[artifact.cipd_path] / api.path.basename(f),
                        )
            else:
                if artifact.HasField("source"):
                    # Parse this target's manifest if we haven't yet parsed any.
                    if not projects:
                        manifest = artifact_dir / f"manifest_{bid}.xml"
                        projects = parse_manifest(api, manifest)

                    if artifact.source.project not in projects:  # pragma: no cover
                        raise api.step.InfraFailure(
                            f"Unknown project: {artifact.source.project}"
                        )

                    # Checkout this project at the appropriate revision if we haven't
                    # already.
                    project = projects[artifact.source.project]
                    if not project.checkout:
                        with api.step.nest(f"checking out {artifact.source.project}"):
                            project.checkout, _ = api.git_checkout(
                                repo=project.repository,
                                revision=project.revision,
                            )
                    file_src = project.checkout / fp
                    destination = artifact.source.destination
                else:
                    destination = artifact.file.destination
                    if artifact.file.executable:
                        api.file.chmod(f"make {fp} executable", file_src, "0755")

                file_dest = pkg_to_path[artifact.cipd_path] / (destination or fp)
                api.file.ensure_directory(
                    f"ensure destination {file_dest}", api.path.dirname(file_dest)
                )
                api.file.move(
                    f"move {fp} to {artifact.cipd_path} package",
                    file_src,
                    file_dest,
                )


# Parses a given Android manifest, returning the dictionary mapping project name to its
# associated Project object (with a None `checkout` field).
def parse_manifest(api, manifest) -> dict[str, Project]:
    name_to_properties = api.python3(
        f"parse manifest: {api.path.basename(manifest)}",
        [api.resource("parse_manifest.py"), "--manifest", manifest],
        stdout=api.json.output(),
        step_test_data=lambda: api.json.test_api.output_stream(
            {
                TEST_PROJECT: {
                    "repository": f"sso://android/{TEST_PROJECT}",
                    "revision": "a1b2c3",
                }
            }
        ),
    ).stdout
    projects = {}
    for name, props in name_to_properties.items():
        projects[name] = Project(
            repository=props["repository"], revision=props["revision"], checkout=None
        )
    return projects


def GenTests(api):
    def properties(**kwargs):
        defaults = {
            "git_branch": "android-branch",
            "artifact_specs": [
                {
                    "target": "build-target",
                    "cipd_path": "path/to/pkg",
                    "file_path": "folder2.zip",
                    "archive": {
                        "root": "secrets/",
                    },
                },
                {
                    "target": "build-target",
                    "cipd_path": "path/to/pkg2",
                    "file_path": "binary2",
                    "file": {
                        "destination": "bin/binary2",
                        "executable": True,
                    },
                },
                {
                    "target": "build-target",
                    "cipd_path": "path/to/pkg",
                    "file_path": "LICENSE",
                    "source": {
                        "project": "myproject",
                    },
                },
            ],
        }
        return api.properties(**{**defaults, **kwargs})

    yield (
        api.buildbucket_util.test("basic")
        + properties(patch_version=1)
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg bid:1@1234567",
            api.cipd.example_search("path/to/pkg", []),
        )
    )

    yield (api.buildbucket_util.test("dry_run") + properties(dry_run=True))

    yield (api.buildbucket_util.test("pkg_already_exists") + properties())

    yield (
        api.buildbucket_util.test("android_downloader_failed_bid", status="FAILURE")
        + properties()
        + api.step_data(
            "find latest build containing all artifacts.get latest bid from Android build for android-branch",
            retcode=1,
            stdout=api.raw_io.output_text(""),
        )
    )

    yield (
        api.test("android_downloader_non_numeric_bid", status="INFRA_FAILURE")
        + properties()
        + api.step_data(
            "find latest build containing all artifacts.get latest bid from Android build for android-branch",
            stdout=api.raw_io.output_text("deadbeef"),
        )
    )

    yield (
        api.test("android_downloader_empty_bid", status="INFRA_FAILURE")
        + properties()
        + api.step_data(
            "find latest build containing all artifacts.get latest bid from Android build for android-branch",
            stdout=api.raw_io.output_text(""),
        )
    )

    yield (
        api.buildbucket_util.test("tag_one_valid_package")
        + properties(patch_version=2)
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg bid:2@1234567",
            api.cipd.example_search("path/to/pkg", []),
        )
        + api.step_data(
            "upload packages to cipd.get artifact metadata",
            stderr=api.raw_io.output_text("Invalid assembly artifact."),
            retcode=1,
        )
        + api.step_data(
            "upload packages to cipd.get artifact metadata (2)",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "pkg2-repository",
                    "version_sanitized": "pkg2-version",
                    "name_sanitized": "pkg2-name"
                }
                """
            ),
        )
    )
