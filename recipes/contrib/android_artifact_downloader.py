# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Downloads Android artifacts from go/ab then uploads to CIPD."""

from __future__ import annotations

import contextlib
import textwrap
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlparse

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.contrib.android_artifact_downloader import (
    AndroidBuildArtifactSpec,
    InputProperties,
)

from RECIPE_MODULES.fuchsia import (
    artifact_versioning as artifact_versioning_module,
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    cipd_ensure as cipd_ensure_module,
    cipd_util as cipd_util_module,
    gitiles as gitiles_module,
    python3 as python3_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    archive as archive_module,
    cipd as cipd_module,
    file as file_module,
    futures as futures_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    archive: archive_module.API
    artifact_versioning: artifact_versioning_module.API
    cas_util: cas_util_module.API
    cipd: cipd_module.API
    cipd_ensure: cipd_ensure_module.API
    cipd_util: cipd_util_module.API
    file: file_module.API
    futures: futures_module.API
    gitiles: gitiles_module.API
    json: json_module.API
    path: path_module.API
    python3: python3_module.API
    raw_io: raw_io_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    cipd: cipd_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


# Cloud project used for Android Build API v4 quota when authenticating with
# the builder's ambient service account.
USER_PROJECT = "fuchsia-hsp"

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

# Cap concurrent CIPD/CAS uploads to avoid rate-limiting.
MAX_CONCURRENT_UPLOADS = 5

# Cap concurrent archive extractions to avoid saturating disk I/O.
MAX_CONCURRENT_EXTRACTS = 5

# Reusable test data for an Android project name
TEST_PROJECT = "myproject"


@dataclass
class Project:
    """A project in a given Android checkout."""

    name: str
    host: str
    revision: str


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> RawResult | None:
    """Checks latest available build from the target branch containing all
    targets, then build and upload cipd packages if they don't already exist
    for that build id.
    """

    # The android_downloader tool doesn't expect all of the artifact metadata,
    # so this formats them into a dict<string><array<string>> for consumption.
    ad_artifacts = defaultdict(list)
    file_specs_by_key: dict[tuple[str, str], list[AndroidBuildArtifactSpec]] = (
        defaultdict(list)
    )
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
        elif artifact_spec.HasField("file") or artifact_spec.HasField("archive"):
            if artifact_spec.file_path not in ad_artifacts[artifact_spec.target]:
                # Avoid downloading the same artifact multiple times when multiple
                # specs share the same (target, file_path) with different cipd_paths.
                ad_artifacts[artifact_spec.target] += [artifact_spec.file_path]
            if artifact_spec.HasField("file"):
                file_specs_by_key[
                    (artifact_spec.target, artifact_spec.file_path)
                ].append(artifact_spec)

    luci_auth = api.cipd_ensure(
        api.resource("luci_auth/cipd.ensure"),
        "infra/tools/luci-auth/${platform}",
    )
    ab_downloader = api.cipd_ensure(
        api.resource("android_downloader/cipd.ensure"),
        "turquoise_internal/infra/android-build-downloader/${platform}",
    )

    if props.build_id:
        # Caller has specified an exact build to use.
        bid = str(props.build_id)
    else:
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
    args = ab_downloader_base_args(luci_auth, ab_downloader) + [
        "-bid",
        bid,
        "-output",
        download_root,
        "-branch",
        props.git_branch,
    ]

    for target, paths in ad_artifacts.items():
        for p in paths:
            args.extend(["-artifact", f"{target},{p}"])

    api.step(f"download artifacts from branch: {props.git_branch} bid: {bid}", args)

    # Apply transformations to downloaded artifacts to shape them for upload
    # to CIPD.
    pkg_to_path = {
        pkg: api.path.mkdtemp(pkg.replace("/", "-")) for pkg in all_cipd_packages
    }

    apply_transformations(
        api,
        props.artifact_specs,
        file_specs_by_key,
        bid,
        download_root,
        pkg_to_path,
    )

    # Report version history before setting any `version:` tags on CIPD.
    # This ensures if the recipe crashes before a version is reported, the next run of this recipe
    # will have an accurate view of the previous version, mitigating version history fragmentation
    # on the upstream artifact versioning server.
    # Note: If the recipe crashes after version reporting, subsequent reattempts against the same
    # bid will raise a StepException.
    if not props.dry_run:
        report_version_history(api, pkg_to_path)

    upload_service = "cas" if props.dry_run else "cipd"
    upload_sem = api.futures.make_bounded_semaphore(MAX_CONCURRENT_UPLOADS)
    aborted = False
    with api.step.nest(f"upload packages to {upload_service}"):
        if props.dry_run:
            api.cas_util.ensure()

        def upload_one(pkg: str, path: config_types.Path) -> None:
            nonlocal aborted
            with upload_sem:
                if aborted:
                    return
                try:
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
                except BaseException:
                    aborted = True
                    raise

        upload_futures = [
            api.futures.spawn(upload_one, pkg, path)
            for pkg, path in pkg_to_path.items()
        ]
        try:
            with cast(
                contextlib.AbstractContextManager[Iterator[Any]],
                api.futures.iwait(upload_futures),
            ) as done:
                for future in done:
                    future.result()
        except BaseException:
            for pending in upload_futures:
                pending.cancel()
            raise

    # Report artifacts to the upstream server after uploading all of them to CIPD.
    # This mitigates the impact of artifact name collisions.
    with api.step.nest("register artifact versions"):
        for pkg, artifact_path in pkg_to_path.items():
            artifact = api.artifact_versioning.get_artifact_metadata(artifact_path)
            if artifact:
                if props.dry_run:
                    api.artifact_versioning.register_artifact_preflight(
                        repository=artifact.repository,
                        artifact_src=artifact_path,
                    )
                else:
                    api.artifact_versioning.register_artifact(
                        repository=artifact.repository,
                        version=artifact.version,
                        artifact_src=artifact_path,
                        artifact_dest=pkg,
                        artifact_tag=f"version:{artifact.version}",
                        dryrun=False,
                    )

    return RawResult(
        status=common.SUCCESS,
        summary_markdown=f"successfully uploaded packages to {upload_service}: {all_cipd_packages}.",
    )


def ab_downloader_base_args(
    luci_auth: config_types.Path, ab_downloader: config_types.Path
) -> list[str | config_types.Path]:
    return [
        luci_auth,
        "context",
        "-scopes",
        " ".join(SCOPES),
        "--",
        ab_downloader,
        "-user_project",
        USER_PROJECT,
    ]


def find_bid(
    api: DEPS,
    artifacts: Mapping[str, Sequence[str]],
    branch: str,
    luci_auth: config_types.Path,
    ab_downloader: config_types.Path,
) -> str:
    with api.step.nest("find latest build containing all artifacts"):
        args = ab_downloader_base_args(luci_auth, ab_downloader) + [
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
            step_test_data=lambda: cast(
                raw_io_module.TEST_API, api.raw_io.test_api
            ).stream_output_text("1234567"),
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


def check_if_build_exists(
    api: DEPS, cipd_tag: str, cipd_pkg_paths: Iterable[str]
) -> bool:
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


def apply_transformations(
    api: DEPS,
    artifacts: Iterable[AndroidBuildArtifactSpec],
    file_specs_by_key: dict[tuple[str, str], list[AndroidBuildArtifactSpec]],
    bid: str,
    download_root: config_types.Path,
    pkg_to_path: Mapping[str, config_types.Path],
) -> None:
    # TODO(fxb/125660): move transformations to android_downloader.
    """Apply transformations to files to make them suitable for the package.
    This currently supports a minimum set of exclusive transformations:
    extract - unpack from a compressed file
    make_executable - chmod +x
    """
    # We maintain a map of project name to Project object. These can be parsed
    # for any target.
    projects: dict[str, Project] = {}
    artifact_list = list(artifacts)
    with api.step.nest("apply transformations to downloaded files"):
        archive_items: list[
            tuple[int, AndroidBuildArtifactSpec, str, config_types.Path]
        ] = []
        for idx, artifact in enumerate(artifact_list):
            if artifact.HasField("archive"):
                fp = artifact.file_path.replace("{bid}", str(bid))
                file_src = download_root / artifact.target / fp
                archive_items.append((idx, artifact, fp, file_src))

        # Pre-extract archive specs concurrently into isolated temp dirs before
        # moving files into package dirs in spec order, preserving overwrite
        # ordering when multiple specs share a cipd_path.
        extracted_by_idx: dict[int, config_types.Path] = {}
        if archive_items:
            extract_sem = api.futures.make_bounded_semaphore(MAX_CONCURRENT_EXTRACTS)
            aborted = False

            def extract_one(
                idx: int,
                artifact: AndroidBuildArtifactSpec,
                fp: str,
                file_src: config_types.Path,
            ) -> None:
                nonlocal aborted
                with extract_sem:
                    if aborted:
                        return
                    try:
                        ext_root = api.path.mkdtemp(f"{artifact.target}_{fp}")
                        # Nest under target/filepath when multiple archives
                        # extract concurrently so interleaved steps stay
                        # identifiable without changing single-archive steps.
                        nest: contextlib.AbstractContextManager[Any] = (
                            api.step.nest(f"{artifact.target}/{fp}")
                            if len(archive_items) > 1
                            else contextlib.nullcontext()
                        )
                        with nest:
                            api.archive.extract(
                                f"extract {fp}",
                                archive_file=file_src,
                                output=ext_root,
                                include_files=artifact.archive.files,
                            )
                        if artifact.archive.root:
                            ext_root = api.path.cast_to_path(
                                api.path.abspath(ext_root / artifact.archive.root)
                            )
                        extracted_by_idx[idx] = ext_root
                    except BaseException:
                        aborted = True
                        raise

            extract_futures = [
                api.futures.spawn(extract_one, idx, artifact, fp, file_src)
                for idx, artifact, fp, file_src in archive_items
            ]
            try:
                with cast(
                    contextlib.AbstractContextManager[Iterator[Any]],
                    api.futures.iwait(extract_futures),
                ) as done:
                    for future in done:
                        future.result()
            except BaseException:
                for pending in extract_futures:
                    pending.cancel()
                raise

        for idx, artifact in enumerate(artifact_list):
            # Special handling for `contents` spec which doesn't fetch anything.
            if artifact.HasField("contents"):
                # `target` and `file_path` fields are meaningless here since
                # we aren't pulling anything from Android, error out if they
                # are specified to avoid any confusion.
                if artifact.target or artifact.file_path:
                    raise api.step.InfraFailure(
                        "Artifacts using ContentsSpec cannot specify `target` or `file_path`"
                    )

                relative_dest = artifact.contents.destination
                absolute_dest = pkg_to_path[artifact.cipd_path] / relative_dest
                api.file.ensure_directory(
                    f"ensure destination {relative_dest}",
                    api.path.dirname(absolute_dest),
                )
                api.file.write_text(
                    f"write {relative_dest}", absolute_dest, artifact.contents.contents
                )

                continue

            # Populate the placeholder {bid} with the actual bid.
            fp = artifact.file_path.replace("{bid}", str(bid))
            artifact_dir = download_root / artifact.target
            file_src = artifact_dir / fp

            if artifact.HasField("archive"):
                ext_root = extracted_by_idx[idx]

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
            elif artifact.HasField("source"):
                # Parse this target's manifest if we haven't yet parsed any.
                if not projects:
                    manifest = artifact_dir / f"manifest_{bid}.xml"
                    projects = parse_manifest(api, manifest)

                if artifact.source.project not in projects:  # pragma: no cover
                    raise api.step.InfraFailure(
                        f"Unknown project: {artifact.source.project}"
                    )

                # Fetch the desired file from Gitiles.
                project = projects[artifact.source.project]
                file_contents = api.gitiles.fetch(
                    host=project.host,
                    project=project.name,
                    path=fp,
                    ref=project.revision,
                    test_data=f"file contents of {fp}".encode(),
                )
                file_src = api.path.mkstemp()
                api.file.write_raw(f"write {fp}", file_src, file_contents)
                file_dest = pkg_to_path[artifact.cipd_path] / (
                    artifact.source.destination or fp
                )
                api.file.ensure_directory(
                    f"ensure destination {file_dest}", api.path.dirname(file_dest)
                )
                api.file.move(
                    f"move {fp} to {artifact.cipd_path} package",
                    file_src,
                    file_dest,
                )
            else:
                file_specs = file_specs_by_key.pop(
                    (artifact.target, artifact.file_path), None
                )
                if not file_specs:
                    continue
                if len({s.file.executable for s in file_specs}) > 1:
                    raise api.step.InfraFailure(
                        f"Conflicting executable settings for {artifact.target}/{fp}"
                    )
                if file_specs[0].file.executable:
                    api.file.chmod(f"make {fp} executable", file_src, "0755")
                for i, spec in enumerate(file_specs):
                    file_dest = pkg_to_path[spec.cipd_path] / (
                        spec.file.destination or fp
                    )
                    api.file.ensure_directory(
                        f"ensure destination {file_dest}",
                        api.path.dirname(file_dest),
                    )
                    if i < len(file_specs) - 1:
                        api.file.copy(
                            f"copy {fp} to {spec.cipd_path} package",
                            file_src,
                            file_dest,
                        )
                    else:
                        api.file.move(
                            f"move {fp} to {spec.cipd_path} package",
                            file_src,
                            file_dest,
                        )


# Parses a given Android manifest, returning the dictionary mapping project name to its
# associated Project object (with a None `checkout` field).
def parse_manifest(api: DEPS, manifest: config_types.Path) -> dict[str, Project]:
    name_to_properties = api.python3(
        f"parse manifest: {api.path.basename(manifest)}",
        [api.resource("parse_manifest.py"), "--manifest", manifest],
        stdout=api.json.output(),
        step_test_data=lambda: cast(
            json_module.TEST_API, api.json.test_api
        ).output_stream(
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
        url = urlparse(props["repository"])
        projects[name] = Project(
            name=name,
            host=url.hostname,
            revision=props["revision"],
        )
    return projects


def warn(api: DEPS, text: str) -> None:
    # It doesn't look like there's a better way to issue a warning: https://crbug.com/40581344.
    api.step.empty(
        text,
        status="EXCEPTION",
        raise_on_failure=False,
    )


def report_version_history(
    api: DEPS, pkg_to_path: Mapping[str, config_types.Path]
) -> None:
    with api.step.nest("report version history"):
        previous_timestamp_versions: list[tuple[int, str]] = []
        current_repository_versions: dict[tuple[str, str], bool] = dict()
        for pkg, path in pkg_to_path.items():
            artifact = api.artifact_versioning.get_artifact_metadata(path)
            if not artifact:
                continue

            # Keep track of this repository + version combination to report.
            # Prefer `dict()` over `set()` to maintain insertion order, ensuring test determinism.
            current_repository_versions[(artifact.repository, artifact.version)] = True

            try:
                cipd_description = api.cipd.describe(pkg, "latest")
            except api.step.StepFailure:
                # This might be the first time we're uploading `pkg`, so just issue a warning here.
                warn(api, f"No previous version found for {pkg}@latest")
                continue

            for tag in cipd_description.tags:
                if tag.tag.startswith("version:"):
                    cipd_version = tag.tag.split(":", 1)[1]
                    previous_timestamp_versions.append(
                        (cipd_description.registered_ts, cipd_version)
                    )

        # Empty `current_repository_versions` means this builder isn't configured to release any
        # assembly artifacts, so quit early.
        if not current_repository_versions:
            return

        # Select the `previous_version` to use.
        previous_version = None
        if previous_timestamp_versions:
            # Multiple `previous_versions` can indicate that we suspended and then resumed the
            # release of an artifact, making the oldest previous version poisonous and unreliable.
            # If we use it, we'd be unable to bisect any version captured in the span of
            # `previous_versions` against any future versions.
            # It's less accurate to lexographically compare the version strings in
            # `previous_versions`, so prioritize upload timestamp comparison here.
            _, previous_version = max(previous_timestamp_versions)

            unique_previous_versions = list(
                {version: None for _, version in previous_timestamp_versions}
            )
            if len(unique_previous_versions) > 1:
                warn(
                    api,
                    f"Ambiguous previous versions found: {list(unique_previous_versions)}.\n"
                    + f'Selecting "{previous_version}".',
                )
        else:
            # No `previous_versions` can indicate this is the first time we're releasing/versioning
            # any of these packages, resulting in a new version root node in the upstream artifact
            # server.
            warn(
                api,
                "No previous versions found.\n"
                + f"No previous versions will be associated with {list(current_repository_versions)}.",
            )

        # Multiple `current_version` shouldn't be expected, but technically speaking a 1-to-many
        # mapping of previous_version to next_version is allowed, so gracefully handle this here.
        if len(current_repository_versions) > 1:
            warn(
                api,
                f"Multiple current versions found: {list(current_repository_versions)}.\n"
                + "They will all be registered.",
            )

        for repository, current_version in current_repository_versions:
            api.artifact_versioning.register_version(
                repository=repository,
                previous_version=previous_version,
                version=current_version,
                dryrun=False,
            )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        defaults: dict[str, Any] = {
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
                {
                    "target": "",
                    "file_path": "",
                    "cipd_path": "path/to/pkg",
                    "contents": {
                        "destination": "README.md",
                        "contents": textwrap.dedent(
                            """\
                            # Foo

                            ## Bar
                            Baz
                            """
                        ),
                    },
                },
            ],
        }
        defaults.update(kwargs)
        return api.properties(InputProperties(**defaults))

    yield (
        api.buildbucket_util.test("basic")
        + properties(patch_version=1)
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg bid:1@1234567",
            api.cipd.example_search("path/to/pkg", []),
        )
    )

    yield (
        api.buildbucket_util.test("fixed_build_id")
        + properties(build_id=4000)
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg bid:4000",
            api.cipd.example_search("path/to/pkg", []),
        )
    )

    yield (
        api.buildbucket_util.test("duplicate_file_artifact")
        + properties(
            artifact_specs=[
                {
                    "target": "build-target",
                    "cipd_path": "path/to/pkg",
                    "file_path": "binary2",
                    "file": {},
                },
                {
                    "target": "build-target",
                    "cipd_path": "path/to/pkg2",
                    "file_path": "binary2",
                    "file": {},
                },
            ],
        )
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg bid:1234567",
            api.cipd.example_search("path/to/pkg", []),
        )
        + api.post_check(
            lambda check, steps: check(
                steps[
                    "download artifacts from branch: android-branch bid: 1234567"
                ].cmd.count("build-target,binary2")
                == 1
            )
        )
        + api.post_process(
            post_process.MustRun,
            "apply transformations to downloaded files.copy binary2 to path/to/pkg package",
        )
        + api.post_process(
            post_process.MustRun,
            "apply transformations to downloaded files.move binary2 to path/to/pkg2 package",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("conflicting_file_executable", status="INFRA_FAILURE")
        + properties(
            artifact_specs=[
                {
                    "target": "build-target",
                    "cipd_path": "path/to/pkg",
                    "file_path": "binary2",
                    "file": {"executable": True},
                },
                {
                    "target": "build-target",
                    "cipd_path": "path/to/pkg2",
                    "file_path": "binary2",
                    "file": {"executable": False},
                },
            ],
        )
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg bid:1234567",
            api.cipd.example_search("path/to/pkg", []),
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("dry_run")
        + properties(dry_run=True)
        + api.step_data(
            "register artifact versions.get artifact metadata: path-to-pkg_tmp_1.ffx product get-version path-to-pkg_tmp_1",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "foo-repo-should-not-be-registered",
                    "version_sanitized": "foo-version-should-not-be-registered",
                    "name_sanitized": "foo-name-should-not-be-registered"
                }
                """
            ),
        )
    )

    yield (
        api.buildbucket_util.test(
            "dry_run_preflights_artifacts", status="INFRA_FAILURE"
        )
        + properties(dry_run=True)
        + api.step_data(
            "register artifact versions.get artifact metadata: path-to-pkg_tmp_1.ffx product get-version path-to-pkg_tmp_1",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "repository-collision",
                    "version_sanitized": "version-collision",
                    "name_sanitized": "name-collision"
                }
                """
            ),
        )
        + api.step_data(
            "register artifact versions.get artifact metadata: path-to-pkg2_tmp_1.ffx product get-version path-to-pkg2_tmp_1",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "repository-collision",
                    "version_sanitized": "version-collision",
                    "name_sanitized": "name-collision"
                }
                """
            ),
        )
    )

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
        api.buildbucket_util.test(
            "contents_spec_invalid_target", status="INFRA_FAILURE"
        )
        + properties(
            artifact_specs=[
                {
                    "target": "invalid_target",
                    "file_path": "",
                    "cipd_path": "path/to/pkg",
                    "contents": {
                        "destination": "README.md",
                        "contents": "test",
                    },
                },
            ]
        )
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg bid:1234567",
            api.cipd.example_search("path/to/pkg", []),
        )
    )

    yield (
        api.buildbucket_util.test(
            "contents_spec_invalid_file_path", status="INFRA_FAILURE"
        )
        + properties(
            artifact_specs=[
                {
                    "target": "",
                    "file_path": "invalid_file_path",
                    "cipd_path": "path/to/pkg",
                    "contents": {
                        "destination": "README.md",
                        "contents": "test",
                    },
                },
            ]
        )
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg bid:1234567",
            api.cipd.example_search("path/to/pkg", []),
        )
    )

    # Artifact version reporting: Start the release of an artifact.
    yield (
        api.buildbucket_util.test("no_previous_versions")
        + properties()
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg bid:1234567",
            api.cipd.example_search("path/to/pkg", []),
        )
        + api.step_data(
            "report version history.get artifact metadata: path-to-pkg_tmp_1.ffx product get-version path-to-pkg_tmp_1",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "foo-repository",
                    "version_sanitized": "foo-version",
                    "name_sanitized": "pkg-name"
                }
                """
            ),
        )
        + api.step_data(
            "report version history.cipd describe path/to/pkg",
            api.cipd.example_error("not found"),
        )
    )

    # Artifact version reporting: Continue the release of an artifact.
    yield (
        api.buildbucket_util.test("one_versioned_package")
        + properties(patch_version=2)
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg bid:2@1234567",
            api.cipd.example_search("path/to/pkg", []),
        )
        + api.step_data(
            "report version history.get artifact metadata: path-to-pkg_tmp_1.ffx product get-version path-to-pkg_tmp_1",
            stderr=api.raw_io.output_text("Invalid assembly artifact."),
            retcode=1,
        )
        + api.step_data(
            "report version history.get artifact metadata: path-to-pkg2_tmp_1.ffx product get-version path-to-pkg2_tmp_1",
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
        + api.step_data(
            "report version history.cipd describe path/to/pkg2",
            api.cipd.example_describe(
                "path/to/pkg2",
                version="latest",
                test_data_tags=["version:previous-artifact-version"],
            ),
        )
    )

    # Artifact version reporting: Resume the release an artifact.
    yield (
        api.buildbucket_util.test("ambiguous_previous_versions")
        + properties()
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg bid:1234567",
            api.cipd.example_search("path/to/pkg", []),
        )
        + api.step_data(
            "report version history.get artifact metadata: path-to-pkg_tmp_1.ffx product get-version path-to-pkg_tmp_1",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "same-repository",
                    "version_sanitized": "same-version",
                    "name_sanitized": "pkg-name"
                }
                """
            ),
        )
        + api.step_data(
            "report version history.get artifact metadata: path-to-pkg2_tmp_1.ffx product get-version path-to-pkg2_tmp_1",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "same-repository",
                    "version_sanitized": "same-version",
                    "name_sanitized": "pkg2-name"
                }
                """
            ),
        )
        + api.step_data(
            "report version history.cipd describe path/to/pkg",
            api.cipd.example_describe(
                "path/to/pkg",
                version="latest",
                test_data_tags=["version:z-incorrect-old-existing-version"],
                tstamp=100,
            ),
        )
        + api.step_data(
            "report version history.cipd describe path/to/pkg2",
            api.cipd.example_describe(
                "path/to/pkg2",
                version="latest",
                test_data_tags=["version:a-correct-newer-existing-version"],
                tstamp=200,
            ),
        )
    )

    # Artifact version reporting: Release artifacts with different repositories and versions.
    yield (
        api.buildbucket_util.test("different_package_metadata")
        + properties()
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg bid:1234567",
            api.cipd.example_search("path/to/pkg", []),
        )
        + api.step_data(
            "report version history.get artifact metadata: path-to-pkg_tmp_1.ffx product get-version path-to-pkg_tmp_1",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "foo-repository",
                    "version_sanitized": "foo-version",
                    "name_sanitized": "pkg-name"
                }
                """
            ),
        )
        + api.step_data(
            "report version history.get artifact metadata: path-to-pkg2_tmp_1.ffx product get-version path-to-pkg2_tmp_1",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "bar-repository",
                    "version_sanitized": "bar-version",
                    "name_sanitized": "pkg2-name"
                }
                """
            ),
        )
        + api.step_data(
            "report version history.cipd describe path/to/pkg",
            api.cipd.example_describe(
                "path/to/pkg",
                version="latest",
                test_data_tags=["version:previous-artifact-version"],
            ),
        )
        + api.step_data(
            "report version history.cipd describe path/to/pkg2",
            api.cipd.example_describe(
                "path/to/pkg2",
                version="latest",
                test_data_tags=["version:previous-artifact-version"],
            ),
        )
    )

    many_pkg_specs = [
        {
            "target": "",
            "file_path": "",
            "cipd_path": f"path/to/pkg{i}",
            "contents": {
                "destination": "README.md",
                "contents": f"pkg{i}",
            },
        }
        for i in range(MAX_CONCURRENT_UPLOADS + 1)
    ]

    parallel_uploads_test = (
        api.buildbucket_util.test("parallel_uploads_over_limit")
        + properties(artifact_specs=many_pkg_specs)
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg0 bid:1234567",
            api.cipd.example_search("path/to/pkg0", []),
        )
    )
    for i in range(MAX_CONCURRENT_UPLOADS + 1):
        parallel_uploads_test += api.post_process(
            post_process.MustRun,
            f"upload packages to cipd.path/to/pkg{i}.register path/to/pkg{i}",
        )
    yield (
        parallel_uploads_test
        + api.post_process(post_process.MustRun, "register artifact versions")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("upload_failure", status="INFRA_FAILURE")
        + properties(artifact_specs=many_pkg_specs)
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg0 bid:1234567",
            api.cipd.example_search("path/to/pkg0", []),
        )
        + api.step_data(
            "upload packages to cipd.path/to/pkg0.build path/to/pkg0",
            retcode=1,
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"upload packages to cipd.path/to/pkg{MAX_CONCURRENT_UPLOADS}",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "register artifact versions",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("dry_run_upload_failure", status="INFRA_FAILURE")
        + properties(dry_run=True, artifact_specs=many_pkg_specs)
        + api.step_data("upload packages to cas.path/to/pkg0", retcode=1)
        + api.step_data("upload packages to cas.path/to/pkg0 (2)", retcode=1)
        + api.post_process(
            post_process.MustRun,
            "upload packages to cas.install infra/tools/luci/cas.ensure_installed",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "upload packages to cas.read infra revision (2)",
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"upload packages to cas.path/to/pkg{MAX_CONCURRENT_UPLOADS}",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "register artifact versions",
        )
        + api.post_process(post_process.DropExpectation)
    )

    many_archive_specs = [
        {
            "target": f"build-target-{i}",
            "cipd_path": f"path/to/pkg{i}",
            "file_path": f"archive{i}.zip",
            "archive": {},
        }
        for i in range(MAX_CONCURRENT_EXTRACTS + 1)
    ]

    parallel_extracts_test = (
        api.buildbucket_util.test("parallel_extracts_over_limit")
        + properties(artifact_specs=many_archive_specs)
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg0 bid:1234567",
            api.cipd.example_search("path/to/pkg0", []),
        )
    )
    for i in range(MAX_CONCURRENT_EXTRACTS + 1):
        parallel_extracts_test += api.post_process(
            post_process.MustRun,
            f"apply transformations to downloaded files.build-target-{i}/archive{i}.zip.extract archive{i}.zip",
        )
        parallel_extracts_test += api.post_process(
            post_process.MustRun,
            f"apply transformations to downloaded files.move contents of [CLEANUP]/build-target-{i}_archive{i}.zip_tmp_1 to path/to/pkg{i} package",
        )
    yield parallel_extracts_test + api.post_process(post_process.DropExpectation)

    yield (
        api.buildbucket_util.test("extract_failure", status="FAILURE")
        + properties(artifact_specs=many_archive_specs)
        + api.step_data(
            "check if CIPD packages already exist for this bid.cipd search path/to/pkg0 bid:1234567",
            api.cipd.example_search("path/to/pkg0", []),
        )
        + api.step_data(
            "apply transformations to downloaded files.build-target-0/archive0.zip.extract archive0.zip",
            retcode=1,
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"apply transformations to downloaded files.build-target-{MAX_CONCURRENT_EXTRACTS}/archive{MAX_CONCURRENT_EXTRACTS}.zip.extract archive{MAX_CONCURRENT_EXTRACTS}.zip",
        )
        + api.post_process(post_process.DoesNotRun, "upload packages to cipd")
        + api.post_process(post_process.DropExpectation)
    )
