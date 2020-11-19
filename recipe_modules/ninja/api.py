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

    def __call__(
        self,
        build_dir,
        tool=None,
        targets=[],
        step_name="ninja",
        job_count=None,
        build_file=None,
        fail_threshold=None,
        verbose=False,
        **kwargs
    ):
        """Runs Ninja.

        Args:
          build_dir (Path): CD into this directory before executing.
          job_count (int): No. parallel jobs (Ninja default is to guess from available CPUs).
          tool (string): Ninja tool to run, e.g. "graph".
          targets (List(string)): List of targets to build.
          build_file (Path): Ninja build file (default=build.ninja)
          fail_threshold (int): Keep going until this many jobs fail (Ninja default of 1).
          step_name (string): Step name (default: 'ninja').
          verbose (bool): Show all command lines when building.

        Returns:
          The step result of running Ninja.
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
        if build_file:
            ninja_command.extend(["-f", build_file])
        if fail_threshold:
            ninja_command.extend(["-k", fail_threshold])
        if verbose:
            ninja_command.append("-v")
        if tool:
            ninja_command.extend(["-t", tool])

        # Sort the targets for a deterministic ordering. This will ease reviews,
        # as a re-ordering of build logic will yield the same ninja invocation.
        ninja_command.extend(sorted(targets))

        if tool:
            # Run tools directly with ninja since ninja_wrapper.py provides no additional value.
            ninja_step_result = self.m.step(
                step_name, ninja_command, ok_ret="any", **kwargs
            )
            return ninja_step_result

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
                "\n\n(failure summary truncated, see the subbuild's %r link for full "
                "failure details)"
            ) % failure_summary_link

            truncate_length = (
                BUILDBUCKET_MAX_SUMMARY_SIZE
                - len(truncation_message)
                # Include an extra buffer so that a parent build can expose its
                # child's summary as its own summary, with a prefix.
                - 150
            )

            truncated_line = False
            max_line_length = 200
            failure_lines = []
            for line in failure_summary.split("\n"):
                if len(line) > max_line_length:
                    line = line[:max_line_length] + "..."
                    truncated_line = True
                failure_lines.append(line)

            final_summary = "\n".join(failure_lines)
            if len(final_summary) > truncate_length:
                final_summary = final_summary[:truncate_length] + "..."
            elif not truncated_line:
                # No need to include a truncation warning if we didn't truncate
                # any lines or the entire failure summary.
                truncation_message = ""

            raise self.m.step.StepFailure(
                # Render the error details as code in the Milo build summary so
                # that whitespace is respected; otherwise it would be ignored
                # by Milo's markdown renderer.
                "```\n%s\n```%s"
                % (final_summary, truncation_message)
            )

        # Run ninja again in dry run mode with dependency explanation on.
        # The expected outcome is for there to be no work to do.
        ninja_wrapper_explain_args = ninja_wrapper_args + ["-d", "explain", "-n", "-v"]

        ninja_explain_step_result = self.m.python(
            step_name + " confirm no-op",
            script=self.resource("ninja_wrapper.py"),
            args=ninja_wrapper_explain_args,
            stdout=self.m.raw_io.output_text(),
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

        # There shouldn't still be work to do.
        if not self.NO_WORK_PAT.search(ninja_explain_step_result.stdout):
            ninja_explain_step_result.presentation.logs[
                "ninja -d explain -n -v"
            ] = ninja_explain_step_result.stdout

            # This should be an error everywhere; see https://fxbug.dev/61784.
            is_mac = self.m.platform.is_mac
            if is_mac and contains_broken_mac_paths(ninja_explain_step_result.stdout):
                ninja_explain_step_result.presentation.status = self.m.step.WARNING
            else:
                ninja_explain_step_result.presentation.status = self.m.step.FAILURE
                mac_message = ""
                if is_mac:
                    mac_message = (
                        ". If this failure is specific to Mac, confirm that it's not "
                        "related to fxbug.dev/61784."
                    )
                raise self.m.step.StepFailure(
                    "Ninja build did not converge to no-op" + mac_message
                )

        return ninja_step_result

    def set_path(self, path):
        """Sets the path to the Ninja executable."""
        self._exe = path
