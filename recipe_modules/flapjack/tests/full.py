# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Tests for flapjack recipe module."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb
from PB.recipes.fuchsia.flapjack import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    flapjack as flapjack_module,
    git as git_module,
)
from RECIPE_MODULES.recipe_engine import (
    file as file_module,
    json as json_module,
    properties as properties_module,
    raw_io as raw_io_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    checkout: checkout_module.API
    flapjack: flapjack_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    git: git_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> result_pb.RawResult:
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest or "flower",
        remote=props.remote or "https://fuchsia.googlesource.com/integration",
    )

    return api.flapjack(
        checkout_root=checkout.root_dir,
        flapjack_version=props.flapjack_version,
        gcp_project=props.gcp_project,
        config_name=props.config_name,
    )


def GenTests(api: TEST_DEPS) -> Any:
    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        return api.properties(
            InputProperties(
                manifest="flower",
                remote="https://fuchsia.googlesource.com/integration",
                **kwargs,
            )
        )

    report_content = "Vulnerability report content\nFile: src/main.cc\nLine: 12"

    def default_commit_message() -> recipe_test_api.TestData:
        return api.step_data(
            "get commit message",
            api.json.output(
                {
                    "current_revision": "abc12345",
                    "revisions": {
                        "abc12345": {
                            "commit": {
                                "message": "Standard commit message without footers."
                            }
                        }
                    },
                }
            ),
        )

    yield (
        api.buildbucket_util.test("no_relevant_files", tryjob=True)
        + properties()
        + api.git.get_changed_files(
            "get changed files",
            [
                "README.md",
                "OWNERS",
                "src/OWNERS_security",
                "docs/guide.md",
                "build/config.gni",
                "build/rules.bzl",
                "src/BUILD.gn",
                "src/foo_test.cc",
                "src/tests/bar.py",
            ],
        )
        + api.post_check(post_process.MustRun, "skip analysis")
        + api.post_check(post_process.DoesNotRun, "run flapjack audit")
        + api.post_check(
            post_process.SummaryMarkdown,
            "Flapjack was not run: No relevant files modified in this CL.",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("no_vulns_found", tryjob=True)
        + properties()
        + api.git.get_changed_files(
            "get changed files",
            ["src/BUILD.gn", "sdk/fidl/fuchsia.io/io.fidl"],
        )
        + api.step_data("list vulnerabilities", api.file.listdir([]))
        + api.post_check(post_process.DoesNotRun, "skip analysis")
        + api.post_check(post_process.MustRun, "run flapjack audit")
        + api.post_check(post_process.MustRun, "no vulnerabilities found")
        + api.post_check(
            post_process.SummaryMarkdown,
            "Flapjack found no potential vulnerabilities.",
        )
        + api.post_process(post_process.DropExpectation)
    )

    critic_output_reject = """
    some log output
    security_critic: ```json
    {
      "exploitable_probability": 0.1,
      "process_impacted": "none",
      "rce_probability": 0.0,
      "sandbox_escape_probability": 0.0,
      "severity": 4,
      "brief_notes": "Not exploitable."
    }
    ```
    """
    yield (
        api.buildbucket_util.test("critic_rejects", tryjob=True)
        + properties()
        + api.git.get_changed_files("get changed files", ["src/main.cc"])
        + api.step_data("list vulnerabilities", api.file.listdir(["_vuln_1.md"]))
        + api.step_data(
            "criticize _vuln_1.md",
            stdout=api.raw_io.output_text(critic_output_reject),
        )
        + api.step_data(
            "read _vuln_1.md",
            api.file.read_text("File: src/main.cc\nLine: 10"),
        )
        + api.post_check(post_process.MustRun, "criticize _vuln_1.md")
        + api.post_check(post_process.DoesNotRun, "upload 1 findings to ResultDB")
        + api.post_check(
            post_process.SummaryMarkdown,
            "Flapjack found no high-confidence vulnerabilities.",
        )
        + api.post_process(post_process.DropExpectation)
    )

    critic_output_accept = """
    some log output
    security_critic: ```json
    {
      "exploitable_probability": 0.8,
      "process_impacted": "renderer",
      "rce_probability": 0.8,
      "sandbox_escape_probability": 0.0,
      "severity": 1,
      "brief_notes": "Real UAF vulnerability."
    }
    ```
    """
    yield (
        api.buildbucket_util.test("critic_accepts", tryjob=True)
        + properties()
        + api.expect_status("FAILURE")
        + api.git.get_changed_files("get changed files", ["src/main.cc"])
        + api.step_data("list vulnerabilities", api.file.listdir(["_vuln_1.md"]))
        + api.step_data(
            "criticize _vuln_1.md",
            stdout=api.raw_io.output_text(critic_output_accept),
        )
        + api.step_data(
            "read _vuln_1.md",
            api.file.read_text(report_content),
        )
        + default_commit_message()
        + api.post_check(post_process.MustRun, "criticize _vuln_1.md")
        + api.post_check(post_process.MustRun, "read _vuln_1.md")
        + api.post_check(
            post_process.SummaryMarkdown,
            "Flapjack detected 1 high-confidence vulnerability(s) (>=80% exploitable):\n\n• [80%] src/main.cc",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("critic_accepts_with_bypass_footer", tryjob=True)
        + properties()
        + api.git.get_changed_files("get changed files", ["src/main.cc"])
        + api.step_data("list vulnerabilities", api.file.listdir(["_vuln_1.md"]))
        + api.step_data(
            "criticize _vuln_1.md",
            stdout=api.raw_io.output_text(critic_output_accept),
        )
        + api.step_data(
            "read _vuln_1.md",
            api.file.read_text(report_content),
        )
        + api.step_data(
            "get commit message",
            api.json.output(
                {
                    "current_revision": "abc12345",
                    "revisions": {
                        "abc12345": {
                            "commit": {
                                "message": "My commit message\n\nBypass-Vuln-Scanning: b/123456"
                            }
                        }
                    },
                }
            ),
        )
        + api.post_check(post_process.MustRun, "criticize _vuln_1.md")
        + api.post_check(post_process.MustRun, "read _vuln_1.md")
        + api.post_check(post_process.MustRun, "get commit message")
        + api.post_check(
            post_process.SummaryMarkdown,
            "Flapjack detected 1 high-confidence vulnerability(s) (>=80% exploitable):\n"
            "\n• [80%] src/main.cc\n\n"
            "**Note: Build marked as SUCCESS due to 'Bypass-Vuln-Scanning:' commit footer (b/123456).**",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "critic_accepts_with_invalid_bypass_footer", tryjob=True
        )
        + properties()
        + api.expect_status("FAILURE")
        + api.git.get_changed_files("get changed files", ["src/main.cc"])
        + api.step_data("list vulnerabilities", api.file.listdir(["_vuln_1.md"]))
        + api.step_data(
            "criticize _vuln_1.md",
            stdout=api.raw_io.output_text(critic_output_accept),
        )
        + api.step_data(
            "read _vuln_1.md",
            api.file.read_text(report_content),
        )
        + api.step_data(
            "get commit message",
            api.json.output(
                {
                    "current_revision": "abc12345",
                    "revisions": {
                        "abc12345": {
                            "commit": {
                                "message": "My commit message\n\nBypass-Vuln-Scanning: False positive reason."
                            }
                        }
                    },
                }
            ),
        )
        + api.post_check(post_process.MustRun, "criticize _vuln_1.md")
        + api.post_check(post_process.MustRun, "read _vuln_1.md")
        + api.post_check(post_process.MustRun, "get commit message")
        + api.post_check(
            post_process.SummaryMarkdown,
            "Flapjack detected 1 high-confidence vulnerability(s) (>=80% exploitable):\n"
            "\n• [80%] src/main.cc\n\n"
            "**Error: 'Bypass-Vuln-Scanning:' footer ignored. Value must be a valid bug reference (e.g., 'b/<number>', 'fxbug.dev/<number>', or '<number>').**",
        )
        + api.post_process(post_process.DropExpectation)
    )

    critic_output_warning = """
    some log output
    security_critic: ```json
    {
      "exploitable_probability": 0.75,
      "process_impacted": "renderer",
      "rce_probability": 0.5,
      "sandbox_escape_probability": 0.0,
      "severity": 2,
      "brief_notes": "Possible UAF vulnerability."
    }
    ```
    """
    yield (
        api.buildbucket_util.test("critic_warning_only", tryjob=True)
        + properties()
        + api.git.get_changed_files("get changed files", ["src/main.cc"])
        + api.step_data("list vulnerabilities", api.file.listdir(["_vuln_1.md"]))
        + api.step_data(
            "criticize _vuln_1.md",
            stdout=api.raw_io.output_text(critic_output_warning),
        )
        + api.step_data(
            "read _vuln_1.md",
            api.file.read_text(report_content),
        )
        + api.post_check(post_process.MustRun, "criticize _vuln_1.md")
        + api.post_check(post_process.MustRun, "read _vuln_1.md")
        + api.post_check(
            post_process.SummaryMarkdown,
            "Flapjack found no high-confidence vulnerabilities.",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test case: Not a tryjob (Gerrit changes empty)
    yield (
        api.buildbucket_util.test("not_tryjob", tryjob=False)
        + properties()
        + api.expect_status("FAILURE")
        + api.post_process(post_process.DropExpectation)
    )

    # Test case: Critic returns invalid JSON inside markdown block
    critic_output_invalid = """
    some log output
    ```json
    {
      "exploitable_probability": 0.8,
      invalid json here
    }
    ```
    """
    yield (
        api.buildbucket_util.test("critic_invalid_json", tryjob=True)
        + properties()
        + api.git.get_changed_files("get changed files", ["src/main.cc"])
        + api.step_data("list vulnerabilities", api.file.listdir(["_vuln_1.md"]))
        + api.step_data(
            "criticize _vuln_1.md",
            stdout=api.raw_io.output_text(critic_output_invalid),
        )
        + api.post_check(post_process.MustRun, "criticize _vuln_1.md")
        + api.post_process(post_process.DropExpectation)
    )

    # Test case: Critic returns raw JSON (no markdown block)
    critic_output_raw = """
    some log output
    {
      "exploitable_probability": 0.8,
      "process_impacted": "renderer",
      "rce_probability": 0.8,
      "sandbox_escape_probability": 0.0,
      "severity": 1,
      "brief_notes": "Raw JSON format."
    }
    """
    yield (
        api.buildbucket_util.test("critic_raw_json", tryjob=True)
        + properties()
        + api.expect_status("FAILURE")
        + api.git.get_changed_files("get changed files", ["src/main.cc"])
        + api.step_data("list vulnerabilities", api.file.listdir(["_vuln_1.md"]))
        + api.step_data(
            "criticize _vuln_1.md",
            stdout=api.raw_io.output_text(critic_output_raw),
        )
        + api.step_data(
            "read _vuln_1.md",
            api.file.read_text(report_content),
        )
        + default_commit_message()
        + api.post_check(post_process.MustRun, "criticize _vuln_1.md")
        + api.post_check(post_process.MustRun, "read _vuln_1.md")
        + api.post_process(post_process.DropExpectation)
    )

    # Test case: Critic returns no JSON at all
    critic_output_none = """
    some log output with no json blocks whatsoever
    """
    yield (
        api.buildbucket_util.test("critic_no_json", tryjob=True)
        + properties()
        + api.git.get_changed_files("get changed files", ["src/main.cc"])
        + api.step_data("list vulnerabilities", api.file.listdir(["_vuln_1.md"]))
        + api.step_data(
            "criticize _vuln_1.md",
            stdout=api.raw_io.output_text(critic_output_none),
        )
        + api.post_check(post_process.MustRun, "criticize _vuln_1.md")
        + api.post_process(post_process.DropExpectation)
    )

    # Test case: Finding with very long filename (to cover truncation logic)
    long_report_content = (
        "Vulnerability report content\nFile: " + "a" * 80 + "/main.cc\nLine: 12"
    )
    yield (
        api.buildbucket_util.test("critic_accepts_long_filename", tryjob=True)
        + properties()
        + api.expect_status("FAILURE")
        + api.git.get_changed_files("get changed files", ["src/main.cc"])
        + api.step_data("list vulnerabilities", api.file.listdir(["_vuln_1.md"]))
        + api.step_data(
            "criticize _vuln_1.md",
            stdout=api.raw_io.output_text(critic_output_accept),
        )
        + api.step_data(
            "read _vuln_1.md",
            api.file.read_text(long_report_content),
        )
        + default_commit_message()
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("critic_no_file_header_matched", tryjob=True)
        + properties()
        + api.expect_status("FAILURE")
        + api.git.get_changed_files("get changed files", ["src/main.cc"])
        + api.step_data("list vulnerabilities", api.file.listdir(["_vuln_1.md"]))
        + api.step_data(
            "criticize _vuln_1.md",
            stdout=api.raw_io.output_text(critic_output_accept),
        )
        + api.step_data(
            "read _vuln_1.md",
            api.file.read_text("Vulnerability in src/main.cc without header"),
        )
        + default_commit_message()
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("critic_no_file_header_unmatched", tryjob=True)
        + properties()
        + api.expect_status("FAILURE")
        + api.git.get_changed_files("get changed files", ["other/file.cc"])
        + api.step_data("list vulnerabilities", api.file.listdir(["_vuln_1.md"]))
        + api.step_data(
            "criticize _vuln_1.md",
            stdout=api.raw_io.output_text(critic_output_accept),
        )
        + api.step_data(
            "read _vuln_1.md",
            api.file.read_text("Vulnerability completely without filename"),
        )
        + default_commit_message()
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "critic_accepts_public_host_no_upload",
            tryjob=True,
            git_repo="https://fuchsia.googlesource.com/fuchsia",
        )
        + properties()
        + api.expect_status("FAILURE")
        + api.git.get_changed_files("get changed files", ["src/main.cc"])
        + api.step_data("list vulnerabilities", api.file.listdir(["_vuln_1.md"]))
        + api.step_data(
            "criticize _vuln_1.md",
            stdout=api.raw_io.output_text(critic_output_accept),
        )
        + api.step_data(
            "read _vuln_1.md",
            api.file.read_text(report_content),
        )
        + default_commit_message()
        + api.post_check(post_process.MustRun, "criticize _vuln_1.md")
        + api.post_check(post_process.DoesNotRun, "upload 1 findings to ResultDB")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "critic_accepts_internal_host_upload",
            tryjob=True,
            git_repo="https://turquoise-internal.googlesource.com/fuchsia",
        )
        + properties()
        + api.expect_status("FAILURE")
        + api.git.get_changed_files("get changed files", ["src/main.cc"])
        + api.step_data("list vulnerabilities", api.file.listdir(["_vuln_1.md"]))
        + api.step_data(
            "criticize _vuln_1.md",
            stdout=api.raw_io.output_text(critic_output_accept),
        )
        + api.step_data(
            "read _vuln_1.md",
            api.file.read_text(report_content),
        )
        + default_commit_message()
        + api.post_check(post_process.MustRun, "criticize _vuln_1.md")
        + api.post_check(post_process.MustRun, "upload 1 findings to ResultDB")
        + api.post_process(post_process.DropExpectation)
    )
