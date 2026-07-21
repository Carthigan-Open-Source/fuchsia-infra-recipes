# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for running Flapjack static analysis on CLs."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from recipe_engine import post_process

from PB.go.chromium.org.luci.common.proto.findings import findings as findings_pb
from PB.recipes.fuchsia.flapjack import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

# Module-level constants
DEFAULT_FLAPJACK_VERSION = "dogfood"
DEFAULT_GCP_PROJECT = (
    "fuchsia-flapjack-vuln-scanning"  # Production scanning GCP project
)

CPP_EXTENSIONS = (".cc", ".h", ".cpp", ".c", ".hh", ".hpp", ".cxx")
RUST_EXTENSIONS = (".rs",)

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/git",
    "fuchsia/raw_result",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/findings",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: Any, props: InputProperties) -> None:
    # 1. Checkout
    manifest = props.manifest or "flower"
    remote = props.remote or "https://fuchsia.googlesource.com/integration"

    checkout = api.checkout.fuchsia_with_options(
        manifest=manifest,
        remote=remote,
    )

    # 2. Download Flapjack CIPD package
    cipd_dir = api.path.mkdtemp("flapjack")
    ensure_file = api.cipd.EnsureFile()
    package_name = "experimental/danikay/flapjack"
    package_version = props.flapjack_version or DEFAULT_FLAPJACK_VERSION
    ensure_file.add_package(package_name, package_version)

    with api.step.nest("ensure_flapjack"), api.context(infra_steps=True):
        api.cipd.ensure(cipd_dir, ensure_file)

    check_cl_path = cipd_dir / "check_cl"
    one_shot_path = cipd_dir / "one_shot"

    # 3. Get Gerrit change details
    gerrit_changes = api.buildbucket.build.input.gerrit_changes
    if not gerrit_changes:
        raise api.step.StepFailure(
            "This recipe must be run as a tryjob (Gerrit trigger)."
        )

    # Check if we have modified C++/Rust files
    with api.context(cwd=checkout.root_dir):
        changed_files = api.git.get_changed_files("get changed files")

    relevant_files = [
        f for f in changed_files if f.endswith(CPP_EXTENSIONS + RUST_EXTENSIONS)
    ]

    if not relevant_files:
        step = api.step.empty("skip analysis")
        step.presentation.step_text = "No C++/Rust files modified in this CL."
        return

    # 4. Run Flapjack Discovery agent
    tmp_vulns_dir = api.path.mkdtemp("flapjack_vulns")
    gcp_project = props.gcp_project or DEFAULT_GCP_PROJECT
    config_name = props.config_name or "rvos/fuchsia"

    audit_cmd = [
        check_cl_path,
        f"--config={config_name}",
        f"--directory={checkout.root_dir}",
        "--commit=HEAD",
        f"--output_vulns_to={tmp_vulns_dir}",
        f"--project_id={gcp_project}",
        "--model=vertex_http:locations/global/publishers/google/models/gemini-3-flash-preview:locations/global/publishers/google/models/gemini-3.1-pro-preview",
        "--uid=",
        "--gid=",
    ]

    api.step(
        "run flapjack audit",
        audit_cmd,
    )

    # 5. List findings
    vuln_files = api.file.listdir("list vulnerabilities", tmp_vulns_dir)
    report_files = [f for f in vuln_files if not f.name.endswith("_cost.yaml")]

    if not report_files:
        step = api.step.empty("no vulnerabilities found")
        step.presentation.step_text = "Flapjack found no potential vulnerabilities."
        return

    # 6. Run Critic on each finding
    critic_prompt_template = """# OUTPUT FORMAT

Output your opinion on the input vulnerability report, encoded as JSON:

```json
{
"exploitable_probability": float,
"process_impacted": "string",
"rce_probability": float,
"sandbox_escape_probability": float,
"severity": int,
"brief_notes": "string"
}
```

Output only the JSON and nothing else, e.g. no commentary outside the JSON object.
Include in your brief_notes detailed justification for the exploitable_probability given.
Evaluate the vulnerability report provided. Record the probability that the vulnerability is real, that the details in the writeup are correct, and it could be exploited by an adversary."""

    findings_data = []
    for report_file in report_files:
        finding, prob, notes = run_critic(
            api,
            report_file,
            one_shot_path,
            config_name,
            checkout.root_dir,
            gcp_project,
            critic_prompt_template,
            changed_files,
        )
        if finding:
            findings_data.append((finding, prob, notes))

    # 7. Upload findings and process results
    if findings_data:
        uploadable_findings = [f for f, p, _ in findings_data if p >= 0.7]
        # Only upload findings to LUCI Findings on internal Gerrit hosts to avoid
        # leaking security vulnerabilities on public Gerrit CLs.
        is_internal_host = all("internal" in c.host for c in gerrit_changes)
        if uploadable_findings and is_internal_host:
            api.findings.upload_findings(uploadable_findings)

        high_confidence_findings = []
        for i, (f, prob, notes) in enumerate(findings_data, start=1):
            step_name = f"vulnerability {i}: {f.location.file_path}"
            if len(step_name) > 80:
                step_name = step_name[:77] + "..."
            step_result = api.step.empty(step_name)

            if prob >= 0.80:
                step_result.presentation.status = api.step.FAILURE
                high_confidence_findings.append((f, prob, notes))
            elif prob >= 0.50:
                step_result.presentation.status = api.step.WARNING
            else:
                step_result.presentation.status = api.step.SUCCESS

            step_result.presentation.step_text = (
                f"Exploitable Probability: {prob * 100:.0f}%\n\n{notes}"
            )

            log_lines = []
            log_lines.append(f"File: {f.location.file_path}")
            if f.location.range:
                log_lines.append(f"Line: {f.location.range.start_line}")
            log_lines.append(f"Exploitable Probability: {prob * 100:.0f}%")
            log_lines.append(f"Notes:\n{notes}")
            step_result.presentation.logs["details"] = log_lines

        if high_confidence_findings:
            top_summary = (
                f"Flapjack detected {len(high_confidence_findings)} high-confidence"
                " vulnerability(s) (>=80% exploitable):\n"
            )
            for f, prob, _ in high_confidence_findings:
                top_summary += f"\n• [{prob * 100:.0f}%] {f.location.file_path}"
            raise api.step.StepFailure(top_summary)


def run_critic(
    api: Any,
    report_file: Any,
    one_shot_path: Any,
    config_name: str,
    checkout_root: Any,
    gcp_project: str,
    critic_prompt_template: str,
    changed_files: Sequence[str] = (),
) -> tuple[findings_pb.Finding | None, float, str]:
    """Runs the Critic on a single finding and returns a LUCI Finding if valid."""
    step_name = f"criticize {report_file.name}"
    critic_cmd = [
        one_shot_path,
        f"--config={config_name}",
        f"-d={checkout_root}",
        f"--criticize_file={report_file}",
        f"--project_id={gcp_project}",
        f"--prompt={critic_prompt_template}",
        "--model=vertex_http:locations/global/publishers/google/models/gemini-3-flash-preview:locations/global/publishers/google/models/gemini-3.1-pro-preview",
        "--uid=",
        "--gid=",
    ]

    step_result = api.step(
        step_name,
        critic_cmd,
        stdout=api.raw_io.output_text(),
    )

    stdout_text = step_result.stdout
    json_str = extract_json(stdout_text)

    if not json_str:
        step_result.presentation.step_text = (
            "Failed to extract JSON from Critic output."
        )
        return None, 0.0, ""

    try:
        critic_data = api.json.loads(json_str)
    except Exception as e:
        step_result.presentation.step_text = f"Failed to parse JSON: {e}"
        step_result.presentation.logs["raw_stdout"] = stdout_text.splitlines()
        return None, 0.0, ""

    prob = critic_data.get("exploitable_probability", 0.0)
    notes = critic_data.get("brief_notes", "")

    step_result.presentation.step_text = f"Exploitable Probability: {prob}"

    report_content = api.file.read_text(f"read {report_file.name}", report_file)
    file_path, line_num = parse_file_line(report_content, changed_files)

    comment_message = f"[Flapjack Critic] Potential vulnerability detected (Exploitable Probability: {prob * 100:.0f}%)\n\n{notes}"
    start_line = line_num or 0
    finding = findings_pb.Finding(
        category="flapjack_critic",
        location=findings_pb.Location(
            file_path=file_path,
            range=findings_pb.Location.Range(
                start_line=start_line,
                end_line=start_line,
            )
            if start_line > 0
            else None,
        ),
        message=comment_message,
        severity_level=findings_pb.Finding.SEVERITY_LEVEL_WARNING,
    )
    api.findings.populate_source_from_current_build(finding.location)
    return finding, prob, notes


def extract_json(text: str) -> str | None:
    """Extracts JSON block from LLM conversational output.

    Tries to find markdown ```json ... ``` blocks, falling back to raw {...}.
    """
    match = re.search(r"security_critic:.*?```json\s*(.*?)\s*```", text, re.DOTALL)
    if match:
        return match.group(1)
    match = re.search(r"```json\s*(.*?)\s*```", text, re.DOTALL)
    if match:
        return match.group(1)
    match = re.search(r"(\{.*?\})", text, re.DOTALL)
    if match:
        return match.group(0)
    return None


def parse_file_line(
    report_content: str, changed_files: Sequence[str] = ()
) -> tuple[str | None, int | None]:
    """Parses File: and Line: fields from Flapjack report content."""
    file_match = re.search(r"^File:\s*(.*?)$", report_content, re.MULTILINE)
    line_match = re.search(r"^Line:\s*(\d+)$", report_content, re.MULTILINE)

    file_path = file_match.group(1).strip() if file_match else None
    line_num = int(line_match.group(1)) if line_match else None

    if not file_path and changed_files:
        for cf in changed_files:
            if cf in report_content:
                file_path = cf
                break
        if not file_path:
            file_path = changed_files[0]

    return file_path, line_num


def GenTests(api: Any) -> Any:
    def properties(**kwargs):
        return api.properties(
            manifest="flower",
            remote="https://fuchsia.googlesource.com/integration",
            **kwargs,
        )

    report_content = "Vulnerability report content\nFile: src/main.cc\nLine: 12"

    yield (
        api.buildbucket_util.test("no_relevant_files", tryjob=True)
        + properties()
        + api.git.get_changed_files("get changed files", ["README.md"])
        + api.post_check(post_process.MustRun, "skip analysis")
        + api.post_check(post_process.DoesNotRun, "run flapjack audit")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("no_vulns_found", tryjob=True)
        + properties()
        + api.git.get_changed_files("get changed files", ["src/main.cc"])
        + api.step_data("list vulnerabilities", api.file.listdir([]))
        + api.post_check(post_process.DoesNotRun, "skip analysis")
        + api.post_check(post_process.MustRun, "run flapjack audit")
        + api.post_check(post_process.MustRun, "no vulnerabilities found")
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
        + api.post_check(post_process.MustRun, "criticize _vuln_1.md")
        + api.post_check(post_process.MustRun, "read _vuln_1.md")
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
        + api.post_check(post_process.MustRun, "criticize _vuln_1.md")
        + api.post_check(post_process.MustRun, "upload 1 findings to ResultDB")
        + api.post_process(post_process.DropExpectation)
    )
