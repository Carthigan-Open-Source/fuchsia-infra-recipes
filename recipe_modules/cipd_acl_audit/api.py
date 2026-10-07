# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from recipe_engine import recipe_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb
from PB.recipe_engine import result as result_pb
from PB.recipe_modules.fuchsia.cipd_acl_audit.options import Options

Rule = Options.Rule

DEFAULT_RETRIES = 3
SCAN_TIMEOUT_SECS = 30 * 60
SCAN_STEP_NAME = "scan cipd acls"
AUDIT_STEP_NAME = "audit cipd acls"


@dataclass(frozen=True)
class Violation:
    """A single CIPD ACL grant that breaks one rule."""

    rule: int
    package_path: str
    role: str
    principal: str
    description: str
    modified_by: str = ""

    @property
    def key(self) -> tuple[int, str, str]:
        """The tuple an Options.Exception has to match to excuse this."""
        return (self.rule, self.package_path, self.principal)

    def format_line(self) -> str:
        mod = f" (modified by {self.modified_by})" if self.modified_by else ""
        grant = f" [{self.role}] {self.principal}" if self.role else ""
        return (
            f"[{Rule.Name(self.rule)}] {self.package_path}:"
            f"{grant} - {self.description}{mod}"
        )


@dataclass
class ExceptionList:
    """The configured exceptions, and which of them actually matched.

    Tracking the matches is what stops the list only ever growing: an entry
    that outlives the grant it was written for is reported rather than sitting
    there forever.
    """

    reasons: dict[tuple[int, str, str], str] = field(default_factory=dict)
    used: set[tuple[int, str, str]] = field(default_factory=set)

    @classmethod
    def build(cls, exceptions: Iterable[Options.Exception]) -> ExceptionList:
        return cls(
            reasons={
                (e.rule, e.package_path, e.principal): e.reason for e in exceptions
            }
        )

    def excuses(self, violation: Violation) -> bool:
        if violation.key not in self.reasons:
            return False
        self.used.add(violation.key)
        return True

    def unused(self) -> list[tuple[int, str, str]]:
        return sorted(set(self.reasons) - self.used)


@dataclass(frozen=True)
class Evaluation:
    """What a scan turned into: the findings, and the dead exceptions."""

    violations: list[Violation]
    unused_exceptions: list[tuple[int, str, str]]
    fail_on_violation: bool = True
    fail_on_unused_exception: bool = False


def is_service_account(principal: str) -> bool:
    """Returns True if principal is a Google Service Account."""
    if not principal.startswith("user:"):
        return False
    email = principal[len("user:") :]
    return email.endswith(".gserviceaccount.com")


def is_human_user(principal: str) -> bool:
    """Returns True if principal is a direct human user account."""
    if not principal.startswith("user:"):
        return False
    email = principal[len("user:") :]
    return not email.endswith(".gserviceaccount.com")


def is_group(principal: str) -> bool:
    """Returns True if principal is an auth group."""
    return principal.startswith("group:")


def format_exception_key(key: tuple[int, str, str]) -> str:
    rule, package_path, principal = key
    return f"[{Rule.Name(rule)}] {package_path}: {principal}"


class CipdAclAuditApi(recipe_api.RecipeApi):
    """API for monitoring and auditing CIPD package ACLs."""

    def __call__(self, opts: Options) -> Evaluation:
        """Scans the configured prefixes and reports what breaks the rules."""
        if not opts.prefixes:
            raise self.m.step.StepFailure(
                "cipd_acl_audit: no prefixes configured; "
                "Options.prefixes must list the prefixes to audit"
            )
        with self.m.step.nest(AUDIT_STEP_NAME) as presentation:
            scan = self.scan_prefixes(opts)
            evaluation = self.evaluate_scan(scan, opts)
            self._present(presentation, scan, evaluation)
        return evaluation

    def raw_result(self, evaluation: Evaluation) -> result_pb.RawResult:
        """Turns an Evaluation into a RawResult with build status and summary."""
        reasons: list[str] = []
        if evaluation.violations and evaluation.fail_on_violation:
            lines = [
                f"Found {len(evaluation.violations)} CIPD ACL security violation(s):"
            ]
            lines.extend(f"* `{v.format_line()}`" for v in evaluation.violations)
            reasons.append("\n".join(lines))
        if evaluation.unused_exceptions and evaluation.fail_on_unused_exception:
            lines = [
                f"{len(evaluation.unused_exceptions)} exception(s) no longer "
                "match anything:"
            ]
            lines.extend(
                f"* `{format_exception_key(k)}`" for k in evaluation.unused_exceptions
            )
            reasons.append("\n".join(lines))
        return result_pb.RawResult(
            status=common_pb.FAILURE if reasons else common_pb.SUCCESS,
            summary_markdown="\n\n".join(reasons),
        )

    def scan_prefixes(self, opts: Options) -> dict[str, dict]:
        """Collects the distinct ACL grants under each prefix in a single step.

        Returns the per-prefix results produced by resources/scan_acls.py.
        """
        prefixes = [p.name for p in opts.prefixes]
        payload = {
            "cipd": str(self.m.cipd.executable),
            "prefixes": prefixes,
            "include_hidden": (
                opts.include_hidden if opts.HasField("include_hidden") else True
            ),
            "retries": DEFAULT_RETRIES,
        }
        step_result = self.m.python3(
            SCAN_STEP_NAME,
            [
                self.resource("scan_acls.py"),
                "--input",
                self.m.json.input(payload),
                "--output",
                self.m.json.output(),
            ],
            infra_step=True,
            timeout=SCAN_TIMEOUT_SECS,
            step_test_data=lambda: self.m.json.test_api.output({"prefixes": {}}),
        )
        results = (step_result.json.output or {}).get("prefixes") or {}
        # Keep an entry per requested prefix, so a dropped prefix is reported as
        # empty rather than disappearing from the audit.
        return {prefix: results.get(prefix) or {} for prefix in prefixes}

    def evaluate_scan(self, scan: dict[str, dict], opts: Options) -> Evaluation:
        """Evaluates scan results against the policy."""
        exceptions = ExceptionList.build(opts.exceptions)
        private = {p.name: p.private for p in opts.prefixes}
        owner_groups = set(opts.owner_groups)
        public_principals = set(opts.public_principals)

        violations: list[Violation] = []
        for prefix in sorted(scan):
            result = scan[prefix] or {}

            if not result.get("package_count"):
                violations.append(
                    Violation(
                        rule=Rule.EMPTY_PREFIX,
                        package_path=prefix,
                        role="",
                        principal="",
                        description=(
                            "Prefix listed no packages; this usually means the "
                            "audit lost read access rather than that the prefix "
                            "is empty"
                        ),
                    )
                )

            for grant in result.get("grants") or []:
                violations.extend(
                    _check_grant(
                        package_path=grant.get("package_path", ""),
                        role=grant.get("role", ""),
                        principal=grant.get("principal", ""),
                        modified_by=grant.get("modified_by", ""),
                        private=private.get(prefix, False),
                        owner_groups=owner_groups,
                        public_principals=public_principals,
                    )
                )

        # Root-level grants are reachable from every prefix.
        deduped = list(dict.fromkeys(violations))
        fail_on_violation = (
            opts.fail_on_violation if opts.HasField("fail_on_violation") else True
        )
        return Evaluation(
            violations=[v for v in deduped if not exceptions.excuses(v)],
            unused_exceptions=exceptions.unused(),
            fail_on_violation=fail_on_violation,
            fail_on_unused_exception=opts.fail_on_unused_exception,
        )

    def _present(
        self,
        presentation: recipe_api.StepPresentation,
        scan: dict[str, dict],
        evaluation: Evaluation,
    ) -> None:
        """Renders the audit result onto the step presentation."""
        violations = evaluation.violations
        scanned = sum(r.get("scanned_count", 0) for r in scan.values())
        presentation.step_text = (
            f"{len(violations)} violation(s) across {len(scan)} prefixes "
            f"({scanned} paths scanned)"
        )

        errors = [e for r in scan.values() for e in r.get("errors") or []]
        if errors:
            presentation.status = self.m.step.WARNING
            presentation.logs["scan errors"] = errors

        if evaluation.unused_exceptions:
            presentation.logs["unused exceptions"] = [
                format_exception_key(k) for k in evaluation.unused_exceptions
            ]

        if violations:
            presentation.logs["violations"] = [v.format_line() for v in violations]
            presentation.step_summary_text = "\n".join(
                ["### CIPD ACL violations found:", ""]
                + [f"* `{v.format_line()}`" for v in violations]
            )

        if (violations and evaluation.fail_on_violation) or (
            evaluation.unused_exceptions and evaluation.fail_on_unused_exception
        ):
            presentation.status = self.m.step.FAILURE


def _check_grant(
    package_path: str,
    role: str,
    principal: str,
    modified_by: str,
    private: bool,
    owner_groups: set[str],
    public_principals: set[str],
) -> list[Violation]:
    """Evaluates one ACL grant against every rule."""
    depth = 0 if not package_path else len(package_path.split("/"))
    violations: list[Violation] = []

    def report(rule: int, description: str) -> None:
        violations.append(
            Violation(
                rule=rule,
                package_path=package_path,
                role=role,
                principal=principal,
                description=description,
                modified_by=modified_by,
            )
        )

    if role in ("OWNER", "WRITER") and is_human_user(principal):
        report(
            Rule.HUMAN_PRIVILEGE,
            "Direct human user granted OWNER or WRITER permissions",
        )

    if role == "OWNER" and is_service_account(principal):
        report(
            Rule.SERVICE_ACCOUNT_OWNER,
            "Service account granted OWNER permissions",
        )

    if role == "OWNER" and is_group(principal) and principal not in owner_groups:
        report(
            Rule.UNAUTHORIZED_OWNER_GROUP,
            "Unknown or unauthorized group granted OWNER permissions",
        )

    if role == "WRITER" and depth <= 1:
        report(
            Rule.BROAD_WRITER,
            "Broad WRITER permission on top-level folder",
        )

    if role == "WRITER" and is_group(principal):
        report(
            Rule.GROUP_WRITER,
            "Auth group granted WRITER permission",
        )

    if role == "READER" and private and principal in public_principals:
        report(
            Rule.INTERNAL_LEAK,
            "Private path granted public READER permission",
        )

    return violations
