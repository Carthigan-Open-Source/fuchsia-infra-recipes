# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Jiri."""

import functools

from recipe_engine.recipe_api import Property

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/cipd_util",
    "fuchsia/go",
    "fuchsia/gsutil",
    "fuchsia/jiri",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
    "recipe_engine/time",
]

PROPERTIES = {
    "project": Property(kind=str, help="Jiri remote manifest project", default=None),
    "manifest": Property(kind=str, help="Jiri manifest to use"),
    "remote": Property(kind=str, help="Remote manifest repository"),
}

# The current list of platforms that we build for.
GO_OS_ARCH = (
    ("linux", "amd64"),
    ("linux", "arm64"),
    ("darwin", "amd64"),
)


def RunSteps(api, project, manifest, remote):
    start_dir = api.path["start_dir"]

    with api.context(infra_steps=True):
        api.checkout.with_options(
            path=start_dir,
            manifest=manifest,
            remote=remote,
            project=project,
        )
        revision = api.checkout.project(project)["revision"]

    staging_dir = api.path.mkdtemp("jiri")

    with api.context(
        cwd=start_dir.join("go/src/fuchsia.googlesource.com/jiri"),
        env_prefixes={"PATH": [api.go.go_root.join("bin")]},
    ):
        # Run all the tests.
        api.go("build", "./...")
        api.go("test", "-v", "./...")
        api.go("test", "-v", "-race", "./...")

        for goos, goarch in GO_OS_ARCH:
            with api.context(env={"GOOS": goos, "GOARCH": goarch}):
                platform = "%s-%s" % (goos.replace("darwin", "mac"), goarch)

                with api.step.nest(platform):
                    args = [
                        "build",
                        "-o",
                        staging_dir.join("jiri"),
                    ]

                    if not api.buildbucket_util.is_tryjob:
                        build_time = api.time.utcnow().isoformat()
                        ldflags = " ".join(
                            [
                                '-X "fuchsia.googlesource.com/jiri/version.GitCommit=%s"'
                                % revision,
                                '-X "fuchsia.googlesource.com/jiri/version.BuildTime=%s"'
                                % build_time,
                            ]
                        )
                        args.extend(["-ldflags", ldflags])

                    args.append("./cmd/jiri")

                    # Build the package.
                    api.go(*args)

                    if not api.buildbucket_util.is_tryjob:
                        api.cipd_util.upload_package(
                            "fuchsia/tools/jiri/%s" % platform,
                            staging_dir,
                            [api.cipd_util.FilePath(staging_dir.join("jiri"))],
                            {"git_revision": revision},
                            repository=remote,
                        )

                        api.gsutil.upload(
                            "fuchsia-build",
                            staging_dir.join("jiri"),
                            api.gsutil.join("jiri", "%s-%s" % (goos, goarch), revision),
                            unauthenticated_url=True,
                            ok_ret=(0, 1),
                        )


def GenTests(api):
    cipd_search_step_data = []
    for goos, goarch in GO_OS_ARCH:
        platform = "%s-%s" % (goos.replace("darwin", "mac"), goarch)
        cipd_search_step_data.append(
            api.step_data(
                "{0}.cipd.cipd search fuchsia/tools/jiri/{0} git_revision:{1}".format(
                    platform, api.jiri.example_revision
                ),
                api.json.output({"result": []}),
            )
        )

    yield (
        api.status_check.test("ci")
        + api.buildbucket.ci_build(
            git_repo="https://fuchsia.googlesource.com/jiri",
            revision=api.jiri.example_revision,
        )
        + api.properties(
            project="jiri",
            manifest="jiri",
            remote="https://fuchsia.googlesource.com/manifest",
        )
    )
    yield (
        api.status_check.test("ci_new")
        + api.buildbucket.ci_build(
            git_repo="https://fuchsia.googlesource.com/jiri",
            revision=api.jiri.example_revision,
        )
        + api.properties(
            project="jiri",
            manifest="jiri",
            remote="https://fuchsia.googlesource.com/manifest",
        )
        + functools.reduce(lambda a, b: a + b, cipd_search_step_data)
    )
    yield (
        api.status_check.test("cq_try")
        + api.buildbucket.try_build(git_repo="https://fuchsia.googlesource.com/jiri")
        + api.properties(
            project="jiri",
            manifest="jiri",
            remote="https://fuchsia.googlesource.com/manifest",
        )
    )
