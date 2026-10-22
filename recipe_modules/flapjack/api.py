# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe API for Flapjack static analysis."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb
from PB.go.chromium.org.luci.common.proto.findings import findings as findings_pb
from PB.recipe_engine import result as result_pb

if TYPE_CHECKING:
    from . import DEPS

DEFAULT_FLAPJACK_VERSION = "dogfood"
DEFAULT_GCP_PROJECT = (
    "fuchsia-flapjack-vuln-scanning"  # Production scanning GCP project
)


_TEST_PATH_RE = re.compile(
    r"(?:^|/|_|-|\.)(test|tests|testing|unittest|unittests|test_data|testdata)(?:$|/|_|-|\.)",
    re.IGNORECASE,
)


_EXCLUDED_EXTENSIONS = (".bzl", ".gn", ".gni", ".md")


def is_relevant_file(path: str) -> bool:
    """Returns True if the file should be scanned by Flapjack."""
    basename = path.rsplit("/", 1)[-1]
    if basename.startswith("BUILD") or "OWNERS" in basename:
        return False
    if basename.upper().startswith("README") or basename.lower().endswith(
        _EXCLUDED_EXTENSIONS
    ):
        return False
    if _TEST_PATH_RE.search(path):
        return False
    return True


@dataclass
class CriticFinding:
    """A vulnerability finding evaluated by the Flapjack Critic."""

    finding: findings_pb.Finding
    prob: float
    critic_findings: str
    discovery_notes: str


class FlapjackApi(recipe_api.RecipeApi):
    """API for running Flapjack static analysis on changelists."""

    m: DEPS

    def __call__(
        self,
        checkout_root: config_types.Path,
        flapjack_version: str = DEFAULT_FLAPJACK_VERSION,
        gcp_project: str = DEFAULT_GCP_PROJECT,
        config_name: str = "rvos/fuchsia",
    ) -> result_pb.RawResult:
        # Download Flapjack CIPD package
        cipd_dir = self.m.path.mkdtemp("flapjack")
        ensure_file = self.m.cipd.EnsureFile()
        package_name = "experimental/danikay/flapjack"
        package_version = flapjack_version or DEFAULT_FLAPJACK_VERSION
        ensure_file.add_package(package_name, package_version)

        with (
            self.m.step.nest("ensure_flapjack"),
            self.m.context(infra_steps=True),
        ):
            self.m.cipd.ensure(cipd_dir, ensure_file)

        check_cl_path = cipd_dir / "check_cl"
        one_shot_path = cipd_dir / "one_shot"

        # Get Gerrit change details
        gerrit_changes = self.m.buildbucket.build.input.gerrit_changes
        if not gerrit_changes:
            raise self.m.step.StepFailure(
                "This recipe must be run as a tryjob (Gerrit trigger)."
            )

        # Check if we have modified relevant files (excluding BUILD, OWNERS, test, README, and *.md)
        with self.m.context(cwd=checkout_root):
            changed_files = self.m.git.get_changed_files("get changed files")

        relevant_files = [f for f in changed_files if is_relevant_file(f)]

        if not relevant_files:
            step = self.m.step.empty("skip analysis")
            step.presentation.step_text = "No relevant files modified in this CL."
            return result_pb.RawResult(
                summary_markdown="Flapjack was not run: No relevant files modified in this CL.",
                status=common_pb.SUCCESS,
            )

        # Run Flapjack Discovery agent
        tmp_vulns_dir = self.m.path.mkdtemp("flapjack_vulns")
        gcp_project = gcp_project or DEFAULT_GCP_PROJECT
        config_name = config_name or "rvos/fuchsia"

        audit_cmd = [
            check_cl_path,
            f"--config={config_name}",
            f"--directory={checkout_root}",
            "--commit=HEAD",
            f"--output_vulns_to={tmp_vulns_dir}",
            f"--project_id={gcp_project}",
            "--model=vertex_http:locations/global/publishers/google/models/gemini-3-flash-preview:locations/global/publishers/google/models/gemini-3.1-pro-preview",
            "--uid=",
            "--gid=",
        ]

        self.m.step(
            "run flapjack audit",
            audit_cmd,
        )

        # List findings
        vuln_files = self.m.file.listdir("list vulnerabilities", tmp_vulns_dir)
        report_files = [f for f in vuln_files if not f.name.endswith("_cost.yaml")]

        if not report_files:
            step = self.m.step.empty("no vulnerabilities found")
            step.presentation.step_text = "Flapjack found no potential vulnerabilities."
            return result_pb.RawResult(
                summary_markdown="Flapjack found no potential vulnerabilities.",
                status=common_pb.SUCCESS,
            )

        # Run Critic on each finding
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

        findings_data: list[CriticFinding] = []
        for report_file in report_files:
            finding = self._run_critic(
                report_file,
                one_shot_path,
                config_name,
                checkout_root,
                gcp_project,
                critic_prompt_template,
                changed_files,
            )
            if finding:
                findings_data.append(finding)

        # Upload findings and process results
        if findings_data:
            uploadable_findings = [f.finding for f in findings_data if f.prob >= 0.7]
            # Only upload findings to LUCI Findings on internal Gerrit hosts to avoid
            # leaking security vulnerabilities on public Gerrit CLs.
            is_internal_host = all(
                self.m.gerrit.is_internal_host(c.host) for c in gerrit_changes
            )
            if uploadable_findings and is_internal_host:
                self.m.findings.upload_findings(uploadable_findings)

            high_confidence_findings: list[CriticFinding] = []
            for i, f in enumerate(findings_data, start=1):
                step_name = f"vulnerability {i}: {f.finding.location.file_path}"
                if len(step_name) > 80:
                    step_name = step_name[:77] + "..."
                step_result = self.m.step.empty(step_name)

                if f.prob >= 0.80:
                    step_result.presentation.status = self.m.step.FAILURE
                    high_confidence_findings.append(f)
                elif f.prob >= 0.50:
                    step_result.presentation.status = self.m.step.WARNING
                else:
                    step_result.presentation.status = self.m.step.SUCCESS

                step_result.presentation.step_text = (
                    f"Exploitable Probability: {f.prob * 100:.0f}%\n\n"
                    f"--- Discovery Notes ---\n{f.discovery_notes}\n\n"
                    f"--- Critic Assessment ---\n{f.critic_findings}"
                )

                log_lines = []
                log_lines.append(f"File: {f.finding.location.file_path}")
                if f.finding.location.range:
                    log_lines.append(f"Line: {f.finding.location.range.start_line}")
                log_lines.append(f"Exploitable Probability: {f.prob * 100:.0f}%\n")
                log_lines.append(f"--- Discovery Notes ---\n{f.discovery_notes}\n")
                log_lines.append(f"--- Critic Assessment ---\n{f.critic_findings}")
                step_result.presentation.logs["details"] = log_lines

            if high_confidence_findings:
                top_summary = (
                    f"Flapjack detected {len(high_confidence_findings)} high-confidence"
                    " vulnerability(s) (>=80% exploitable):\n"
                )
                for hcf in high_confidence_findings:
                    top_summary += (
                        f"\n• [{hcf.prob * 100:.0f}%] {hcf.finding.location.file_path}"
                    )

                # Fetch commit message and check for Bypass-Vuln-Scanning footer
                commit_message = self.m.gerrit.get_commit_message(
                    "get commit message",
                    gerrit_changes[0].change,
                )
                bypass_footer = self.m.git.read_commit_footer(
                    commit_message, "Bypass-Vuln-Scanning"
                )

                if bypass_footer is not None:
                    # Enforce that the footer value is a structured bug reference.
                    # Permitted formats: 'b/<number>', 'fxbug.dev/<number>', or '<number>'.
                    valid_pattern = r"(?:b/\d+|fxbug\.dev/\d+|\d+)"
                    if re.fullmatch(valid_pattern, bypass_footer, re.IGNORECASE):
                        top_summary += f"\n\n**Note: Build marked as SUCCESS due to 'Bypass-Vuln-Scanning:' commit footer ({bypass_footer}).**"
                        return result_pb.RawResult(
                            summary_markdown=top_summary,
                            status=common_pb.SUCCESS,
                        )
                    else:
                        top_summary += (
                            "\n\n**Error: 'Bypass-Vuln-Scanning:' footer ignored. "
                            "Value must be a valid bug reference (e.g., 'b/<number>', "
                            "'fxbug.dev/<number>', or '<number>').**"
                        )

                return result_pb.RawResult(
                    summary_markdown=top_summary,
                    status=common_pb.FAILURE,
                )

            return result_pb.RawResult(
                summary_markdown="Flapjack found no high-confidence vulnerabilities.",
                status=common_pb.SUCCESS,
            )

        return result_pb.RawResult(
            summary_markdown="Flapjack found no potential vulnerabilities.",
            status=common_pb.SUCCESS,
        )

    def _run_critic(
        self,
        report_file: Any,
        one_shot_path: Any,
        config_name: str,
        checkout_root: Any,
        gcp_project: str,
        critic_prompt_template: str,
        changed_files: Sequence[str] = (),
    ) -> CriticFinding | None:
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

        step_result = self.m.step(
            step_name,
            critic_cmd,
            stdout=self.m.raw_io.output_text(),
        )

        stdout_text = step_result.stdout
        json_str = extract_json(stdout_text)

        if not json_str:
            step_result.presentation.step_text = (
                "Failed to extract JSON from Critic output."
            )
            return None

        try:
            critic_data = self.m.json.loads(json_str)
        except Exception as e:
            step_result.presentation.step_text = f"Failed to parse JSON: {e}"
            step_result.presentation.logs["raw_stdout"] = stdout_text.splitlines()
            return None

        prob = critic_data.get("exploitable_probability", 0.0)
        critic_findings = critic_data.get("brief_notes", "")

        step_result.presentation.step_text = f"Exploitable Probability: {prob}"

        discovery_notes = self.m.file.read_text(f"read {report_file.name}", report_file)
        file_path, line_num = parse_file_line(discovery_notes, changed_files)

        comment_message = (
            f"[Flapjack Critic] Potential vulnerability detected (Exploitable Probability: {prob * 100:.0f}%)\n\n"
            f"--- Discovery Notes ---\n{discovery_notes}\n\n"
            f"--- Critic Assessment ---\n{critic_findings}"
        )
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
        self.m.findings.populate_source_from_current_build(finding.location)
        return CriticFinding(
            finding=finding,
            prob=prob,
            critic_findings=critic_findings,
            discovery_notes=discovery_notes,
        )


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
