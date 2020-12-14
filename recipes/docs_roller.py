# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for generating docs."""

from recipe_engine.recipe_api import Property

COMMIT_MESSAGE = """\
[gndoc] Update GN build arguments documentation

"""

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/build",
    "fuchsia/checkout",
    "fuchsia/gerrit",
    "fuchsia/jiri",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = {
    "manifest": Property(kind=str, help="Jiri manifest to use"),
    "remote": Property(kind=str, help="Remote manifest repository"),
    # Only run the Zircon portion of this if specified. This is because this
    # roller is run on the Fuchsia and the Topaz repos, and will likely be run
    # for other petal repos as they emerge.
    "do_zircon": Property(
        kind=bool, help="Also run for the Zircon GN build", default=False
    ),
    "fint_params_paths": Property(
        kind=dict, help="Mapping from target arch to fint parameter file path"
    ),
}


def RunSteps(api, manifest, remote, do_zircon, fint_params_paths):
    gndoc_path = api.cipd.ensure_tool("fuchsia/tools/gndoc/${platform}", "latest")

    checkout = api.checkout.fuchsia_with_options(
        path=api.path["start_dir"], manifest=manifest, remote=remote,
    )
    docs_dir = checkout.root_dir.join("docs", "gen")

    gn_args_files = []

    # Generate a GN args JSON file for each build target.
    for target, fint_params_path in fint_params_paths.items():
        with api.step.nest(target):
            gn_results = api.build.gen(checkout, fint_params_path)
            gn_args = gn_args_json(
                "gn args --list", api, gn_results, gn_results.fuchsia_build_dir
            )
            # Add targets to final gndoc command
            gn_args_files.append(api.raw_io.input(gn_args))

            if do_zircon and target == "x64":
                zircon_args_file = gn_args_json(
                    "gn args --list (zircon)",
                    api,
                    gn_results,
                    gn_results.zircon_build_dir,
                    root_dir=checkout.root_dir.join("zircon"),
                )
                gndoc(
                    api,
                    gndoc_path,
                    [zircon_args_file],
                    out_file=docs_dir.join("zircon_build_arguments.md"),
                )

    with api.step.nest("gndoc"):
        gndoc(
            api, gndoc_path, gn_args_files, out_file=docs_dir.join("build_arguments.md")
        )

    change = api.auto_roller.attempt_roll(
        api.gerrit.host_from_remote_url(remote),
        gerrit_project="fuchsia",
        repo_dir=checkout.root_dir,
        commit_message=COMMIT_MESSAGE,
    )

    return api.auto_roller.raw_result(change)


def gn_args_json(step_name, api, gn_results, build_dir, root_dir=None):
    """Return a JSON string containing the GN args."""
    cmd = [gn_results.tool("gn"), "args", build_dir, "--list", "--json"]
    if root_dir:
        cmd.append("--root=%s" % root_dir)
    return api.step(
        step_name,
        cmd,
        stdout=api.raw_io.output(),
        step_test_data=lambda: api.json.test_api.output_stream({}),
    ).stdout


def gndoc(api, gndoc_path, args_files, out_file):
    # Get the project list for linkifying (need all projects).
    jiri_projects = api.jiri.project().json.output

    gndoc_cmd = [
        gndoc_path,
        "-key",
        "target_cpu",
        "-out",
        out_file,
        "-s",
        api.json.input(jiri_projects),
    ]
    for path in args_files:
        gndoc_cmd.extend(["-in", path])

    api.step("gndoc", gndoc_cmd)


def GenTests(api):
    roller_success = api.auto_roller.success()

    def properties(**kwargs):
        return api.properties(
            manifest="fuchsia",
            remote="https://fuchsia.googlesource.com/fuchsia",
            fint_params_paths={
                "arm64": "specs/docs-roller-arm64.fint.textproto",
                "x64": "specs/docs-roller-x64.fint.textproto",
            },
            **kwargs
        )

    def gndoc_test_data(project):
        return api.step_data(
            "gndoc.jiri project",
            api.json.output(
                [
                    {
                        "name": "build",
                        "path": "/path/to/build",
                        "relativePath": "build",
                        "remote": "https://fuchsia.googlesource.com/build",
                    }
                ]
            ),
        ) + api.step_data(
            "x64.gn args --list",
            api.json.output(
                [
                    {
                        "current": {
                            "file": "//" + project + "/out/x64/args.gn",
                            "line": 1,
                            "value": '"x64"',
                        },
                        "default": {"value": '""'},
                        "name": "target_cpu",
                    }
                ]
            ),
        )

    yield (
        api.test("fuchsia_docs")
        + api.buildbucket.ci_build(git_repo="https://fuchsia.googlesource.com/garnet")
        + roller_success
        + properties()
        + gndoc_test_data("fuchsia")
    )

    yield (
        api.test("zircon_docs")
        + api.buildbucket.ci_build(git_repo="https://fuchsia.googlesource.com/fuchsia")
        + roller_success
        + properties(do_zircon=True)
        + gndoc_test_data("integration")
        + api.step_data(
            "gndoc.jiri project",
            api.json.output(
                [
                    {
                        "name": "build",
                        "path": "/path/to/build",
                        "relativePath": "build",
                        "remote": "https://fuchsia.googlesource.com/build",
                    }
                ]
            ),
        )
        + api.step_data(
            "x64.gn args --list (zircon)",
            api.json.output(
                [
                    {
                        "current": {
                            "file": "//zircon/out/x64/args.gn",
                            "line": 1,
                            "value": '"x64"',
                        },
                        "default": {"value": '""'},
                        "name": "target_cpu",
                    }
                ]
            ),
        )
    )
