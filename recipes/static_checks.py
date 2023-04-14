# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for checks that require a checkout but not a full build."""


from RECIPE_MODULES.fuchsia.utils import pluralize
from PB.recipes.fuchsia.static_checks import InputProperties
from PB.infra.metadata import Metadata

DEPS = [
    "fuchsia/autocorrelator",
    "fuchsia/build",
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/git",
    "fuchsia/reported_step",
    "fuchsia/utils",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/proto",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
    )

    with api.autocorrelator.context(ci_base_commit=checkout.integration_revision):
        build_results = api.build.with_options(
            checkout=checkout, fint_params_path=props.fint_params_path
        )
        with api.context(cwd=checkout.root_dir):
            check_docs(api, build_results.tool("doc-checker"))
            check_gn_formatting(api, checkout, build_results.tool("gn"))
            check_licenses(api, build_results.tool("check-licenses"))
            check_metadata(api, checkout)


def check_docs(api, doc_checker_tool):
    """Verify structure and content of documentation files.

    Args:
        doc_checker_tool (Path): Path to doc-checker tool.

    Raises:
        StepFailure: One or more errors found in documentation.
    """
    step = api.step(
        "doc check",
        [doc_checker_tool, "--local-links-only"],
        stdout=api.raw_io.output_text(),
        ok_ret="any",
    )

    try:
        step.presentation.logs["stdout"] = step.stdout
        if step.retcode:
            step.presentation.status = api.step.FAILURE
            raise api.step.StepFailure(
                api.buildbucket_util.summary_message(
                    step.stdout,
                    "(failure summary truncated, see `doc check` stdout for full "
                    "failure details)",
                )
            )
    finally:
        api.reported_step.upload("doc_check", step)


def check_gn_formatting(api, checkout, gn_tool):
    """Check gn formatting.

    Does not attempt to suggest fixes; the tricium recipe does that.

    Args:
        checkout (CheckoutResults): CheckoutResults object.
        gn_tool (Path): Path to gn tool.

    Raises:
        StepFailure: One or more GN files are not formatted properly.
    """
    with api.step.nest("gn format"):
        # On try jobs, only check the modified files (with the exception of
        # integration changes, which may be GN rolls that could result in some
        # existing files being considered unformatted). On CI, always check all
        # files.
        if api.buildbucket_util.is_tryjob and not checkout.contains_integration_patch:
            files = checkout.changed_files(
                test_data=["bar/BUILD.gn", "foo.cc", "third_party/foo/BUILD.gn"],
                deleted=False,
            )
        else:
            files = checkout.list_files(
                file="*.gn*",
                test_data="bar/BUILD.gn\nthird_party/foo/BUILD.gn",
            )
            files = [str(api.path.relpath(f, checkout.root_dir)) for f in files]
        files = [
            f for f in files if f.endswith((".gn", ".gni")) and "third_party" not in f
        ]
        if files:
            format_step = api.step(
                "gn format --dry-run",
                [gn_tool, "format", "--dry-run"] + files,
                stdout=api.raw_io.output_text(),
                ok_ret=(0, 2),
            )
            try:
                format_step.presentation.logs["stdout"] = format_step.stdout
                # Retcode 2 indicates that formatting is successful but differs
                # from disk. See `gn help format` for more information.
                if format_step.retcode == 2:
                    format_step.presentation.status = api.step.FAILURE
                    unformatted_files = format_step.stdout.strip("\n").split("\n")
                    header = (
                        f"{pluralize('file', len(unformatted_files))} not formatted: \n"
                    )
                    error_lines = [header] + [
                        f"- {api.path.relpath(f, checkout.root_dir)}"
                        for f in unformatted_files
                    ]
                    raise api.step.StepFailure(
                        api.buildbucket_util.summary_message(
                            "\n".join(error_lines),
                            "(failure summary truncated, see `gn format --dry-run` "
                            "stdout for full failure details)",
                            escape_markdown=False,
                        )
                    )
            finally:
                api.reported_step.upload("gn_format_dry_run", format_step)


def check_licenses(api, check_licenses_tool):
    """Check the validity of licenses.

    Args:
        check_licenses_tool (Path): Path to gn tool.

    Raises:
        StepFailure: One or more errors found in licenses.
    """
    check_licenses_command = [
        check_licenses_tool,
        "-output_license_file=false",
    ]

    step = api.step(
        "check licenses",
        check_licenses_command,
        stderr=api.raw_io.output_text(),
        ok_ret="any",
    )

    try:
        step.presentation.logs["stderr"] = step.stderr
        if step.retcode:
            step.presentation.status = api.step.FAILURE
            raise api.step.StepFailure(
                api.buildbucket_util.summary_message(
                    step.stderr,
                    "(failure summary truncated, see `check licenses` stderr for "
                    "full failure details)",
                )
            )
    finally:
        api.reported_step.upload("check_licenses", step)


def check_metadata(api, checkout):
    """Check the validity of METADATA.textproto files.

    Raises:
        StepFailure: One of more errors found in METADATA.textproto files.
    """
    with api.step.nest("check metadata validity"):
        if api.buildbucket_util.is_tryjob:
            files = checkout.changed_files(deleted=False)
        else:
            files = checkout.list_files(
                file="*METADATA.textproto*",
            )
            files = [str(api.path.relpath(f, checkout.root_dir)) for f in files]
        files = [
            f
            for f in files
            if f.endswith(("METADATA.textproto")) and "third_party" not in f
        ]

        malformed_files = []
        for f in files:
            # read_text expects an absolute path.
            txt = api.file.read_text(
                f"read {api.path.relpath(f, checkout.root_dir)}", f
            )
            try:
                api.proto.decode(txt, Metadata, "TEXTPB")
            except Exception:
                malformed_files.append(f)

        if malformed_files:
            format_step = api.step.empty("METADATA.textproto")
            format_step.presentation.status = api.step.FAILURE

            header = f"{pluralize('file', len(malformed_files))} not formatted: \n"
            error_lines = [header] + [
                f"- {api.path.relpath(f, checkout.root_dir)}" for f in malformed_files
            ]

            api.reported_step.upload("metadata_validity", format_step)
            raise api.step.StepFailure(
                api.buildbucket_util.summary_message(
                    "\n".join(error_lines), "(truncated)"
                )
            )


def GenTests(api):
    source_info = [
        {
            "name": "integration",
            "remote": "https://fuchsia.googlesource.com/integration",
            "revision": "a491082dc1b632bbcd60ba3618d20b503c2de738",
            "relativePath": "integration",
        },
        {
            "name": "fuchsia",
            "remote": "https://fuchsia.googlesource.com/fuchsia",
            "revision": "a491082dc1b632bbcd60ba3618d20b503c2de738",
            "relativePath": ".",
        },
    ]

    def props(**kwargs):
        return api.properties(
            manifest="fuchsia",
            remote="https://fuchsia.googlesource.com/integration",
            fint_params_path="specs/static-checks.textproto",
            **kwargs,
        )

    yield (
        api.buildbucket_util.test("default_ci", tryjob=False)
        + props()
        + api.checkout.source_info(source_info)
    )

    yield (
        api.buildbucket_util.test("default_cq", tryjob=True)
        + props()
        + api.checkout.source_info(source_info)
    )

    yield (
        api.buildbucket_util.test("failed_build", tryjob=True, status="FAILURE")
        + props()
        + api.checkout.source_info(source_info)
        + api.step_data("build.ninja", retcode=1)
    )

    yield (
        api.buildbucket_util.test("failed_doc_check", tryjob=True, status="FAILURE")
        + props()
        + api.checkout.source_info(source_info)
        + api.step_data(
            "doc check",
            api.raw_io.stream_output_text("Found 2 errors."),
            retcode=1,
        )
    )

    yield (
        api.buildbucket_util.test("failed_gn_format", tryjob=True, status="FAILURE")
        + props()
        + api.checkout.source_info(source_info)
        + api.step_data(
            "gn format.gn format --dry-run",
            api.raw_io.stream_output_text("foo/BUILD.gn\nbar/BUILD.gn\n"),
            retcode=2,
        )
    )

    yield (
        api.buildbucket_util.test(
            "failed_licenses_check", tryjob=True, status="FAILURE"
        )
        + props()
        + api.checkout.source_info(source_info)
        + api.step_data(
            "check licenses",
            stderr=api.raw_io.output_text("Encountered prohibited license types."),
            retcode=1,
        )
    )

    yield (
        api.buildbucket_util.test(
            "failed_metadata_textproto_check", tryjob=True, status="FAILURE"
        )
        + props()
        + api.checkout.source_info(source_info)
        # TODO(olivernewman): This step name is referring to the step that seeds the cache.
        # The cache is populated by the `gn format` step. The cache doesn't change inside
        # a RunTests() call. This is confusing as this step should be able to have its own
        # step that isn't referring to a different step.
        + api.git.get_changed_files(
            "gn format.get changed files.git diff-tree",
            ["bar/METADATA.textproto"],
        )
        + api.step_data(
            "check metadata validity.read fuchsia/bar/METADATA.textproto",
            api.file.read_text("malformed proto"),
        )
    )
