# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import re

from recipe_engine import recipe_api

# The maximum number of bytes allowed in a Buildbucket build's summary
# markdown.
BUILDBUCKET_MAX_SUMMARY_SIZE = 4000


class NinjaApi(recipe_api.RecipeApi):
    """APIs for interacting with Ninja.

    Clients must call set_path before using this module, to point to the
    prebuilt Ninja binary.
    """

    NO_WORK_OUTPUT = "ninja: no work to do."
    NO_WORK_PAT = re.compile(r"ninja: Entering directory \S+\n" + NO_WORK_OUTPUT)
    # Allow dirty no-op builds, but only if they appear to be failing on these
    # paths on Mac where the filesystem has a bug. See https://fxbug.dev/61784.
    KNOWN_BROKEN_MAC_PATHS = (
        re.compile(r"/usr/bin/env"),
        re.compile(r"/bin/ln"),
        re.compile(r"/bin/bash"),
    )

    def __init__(self, *args, **kwargs):
        super(NinjaApi, self).__init__(*args, **kwargs)
        self._exe = None

    def build(
        self,
        build_dir,
        targets=(),
        step_name="ninja",
        job_count=None,
        allow_dirty=False,
        **kwargs
    ):
        """Does a build using Ninja.

        Args:
            build_dir (Path): CD into this directory before executing.
            targets (seq(str)): List of targets to build.
            step_name (string): Step name (default: 'ninja').
            job_count (int): No. parallel jobs (Ninja default is to guess
                from available CPUs).
            allow_dirty (bool): Skip the ninja no op check.
            **kwargs (dict): Passed through to `api.step()`.
        """
        ninja_command = self._construct_args(
            build_dir=build_dir, targets=targets, job_count=job_count
        )
        # Use ninja_wrapper to run ninja build
        ninja_wrapper_args = [
            "--ninja_info_output",
            self.m.json.output(add_json_log="on_failure", name="failure_json_summary"),
            "--failure_output",
            self.m.raw_io.output(
                add_output_log="on_failure", name="failure_raw_summary"
            ),
        ]
        ninja_wrapper_args.append("--")
        ninja_wrapper_args.extend(ninja_command)

        test_json = {
            "failures": [
                {
                    "output_nodes": ["a.o"],
                    "rule": "CXX",
                    "output": "error info",
                    "dependencies": ["b/a.cc"],
                }
            ]
        }
        test_failure_output = "[1/1] CXX a.o\nerror info\n"
        step_test_data = lambda: self.m.json.test_api.output(
            test_json, name="failure_json_summary"
        ) + self.m.raw_io.test_api.output(
            test_failure_output, name="failure_raw_summary"
        )

        ninja_step_result = self.m.python(
            step_name,
            script=self.resource("ninja_wrapper.py"),
            args=ninja_wrapper_args,
            step_test_data=step_test_data,
            ok_ret="any",
            **kwargs
        )
        # Handle failure ourselves so we can include the failure summary.
        if ninja_step_result.exc_result.had_timeout:
            raise self.m.step.InfraFailure(step_name, result=ninja_step_result)
        if ninja_step_result.exc_result.retcode:
            ninja_step_result.presentation.status = self.m.step.FAILURE

            failure_summary_link = "failure summary"
            failure_summary = ninja_step_result.raw_io.outputs["failure_raw_summary"]
            ninja_step_result.presentation.logs[failure_summary_link] = failure_summary
            # Trailing newlines take up extra space in the build summary and
            # are almost certainly safe to remove without affecting the meaning
            # of the failure message.
            failure_summary = failure_summary.rstrip()

            # TODO(olivernewman): Add a recipe engine method to construct the
            # Logdog stream URL for a log file, and use that to link directly
            # to the log here instead of referencing the link name.
            # Deterministically constructing the URL requires that the recipe
            # be running under bbagent, so this will not work until bbagent is
            # rolled out to all builders.
            truncation_message = (
                "(failure summary truncated, see the subbuild's %r link for full "
                "failure details)"
            ) % failure_summary_link

            raise self.m.step.StepFailure(
                self.m.buildbucket_util.summary_message(
                    failure_summary, truncation_message
                )
            )

        if allow_dirty:
            return

        # Run ninja again in dry run mode with dependency explanation on.
        # The expected outcome is for there to be no work to do.
        ninja_wrapper_explain_args = ninja_wrapper_args + ["-d", "explain", "-n", "-v"]

        ninja_explain_step_result = self.m.python(
            step_name + " confirm no-op",
            script=self.resource("ninja_wrapper.py"),
            args=ninja_wrapper_explain_args,
            stdout=self.m.raw_io.output_text(),
            stderr=self.m.raw_io.output_text(),
            step_test_data=(
                lambda: self.m.raw_io.test_api.stream_output(
                    "ninja: Entering directory foo\n" + self.NO_WORK_OUTPUT
                )
            ),
        )

        def contains_broken_mac_paths(text):
            for pat in self.KNOWN_BROKEN_MAC_PATHS:
                if pat.search(text):
                    return True
            return False

        stdout = ninja_explain_step_result.stdout
        stderr = ninja_explain_step_result.stderr

        # There shouldn't still be work to do.
        if not self.NO_WORK_PAT.search(stdout) and not self.NO_WORK_PAT.search(stderr):
            ninja_explain_step_result.presentation.logs[
                "`ninja -d explain -n -v` stdout"
            ] = stdout
            ninja_explain_step_result.presentation.logs[
                "`ninja -d explain -n -v` stderr"
            ] = stderr

            # This should be an error everywhere; see https://fxbug.dev/61784.
            is_mac = self.m.platform.is_mac
            if is_mac and contains_broken_mac_paths(ninja_explain_step_result.stderr):
                ninja_explain_step_result.presentation.status = self.m.step.WARNING
            else:
                ninja_explain_step_result.presentation.status = self.m.step.FAILURE
                mac_message = ""
                if is_mac:
                    mac_message = (
                        "If this failure is specific to Mac, confirm that it's not "
                        "related to fxbug.dev/61784."
                    )
                raise self.m.step.StepFailure(
                    "Ninja build did not converge to no-op.\n"
                    + "See: https://fuchsia.dev/fuchsia-src/development/build/ninja_no_op\n"
                    + mac_message
                )

        return ninja_step_result

    def run_tool(
        self, tool, build_dir, targets=(), step_name=None, job_count=None, **kwargs
    ):
        """Run a ninja tool like "graph".

        We run tools directly with ninja since ninja_wrapper.py provides no
        additional value.
        """
        step_name = step_name or "ninja %s" % tool
        command = self._construct_args(
            build_dir=build_dir,
            targets=targets,
            job_count=job_count,
            extra_args=["-t", tool],
        )
        ninja_step_result = self.m.step(step_name, command, ok_ret="any", **kwargs)
        return ninja_step_result

    def set_path(self, path):
        """Sets the path to the Ninja executable."""
        self._exe = path

    def _construct_args(
        self, build_dir, targets, job_count, extra_args=(),
    ):
        """Constructs Ninja command-line args.

        Args:
            build_dir (Path): CD into this directory before executing.
            job_count (int): No. parallel jobs (Ninja default is to guess
                from available CPUs).
            targets (seq(string)): List of targets to build.
            extra_args (seq(str)): Extra command-line flags to pass.
        """
        assert self._exe, "missing executable. Did you call set_path?"

        # Construct command for ninja
        ninja_command = [
            self._exe,
            "-C",
            build_dir,
        ]

        if job_count:
            ninja_command.extend(["-j", job_count])
        if extra_args:
            ninja_command.extend(extra_args)
        # Sort the targets for a deterministic ordering. This will ease reviews,
        # as a re-ordering of build logic will yield the same ninja invocation.
        ninja_command.extend(sorted(targets))
        return ninja_command
