# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb
from PB.recipe_engine import result as result_pb
from PB.recipe_modules.fuchsia.cipd_upload_audit.options import Options

if TYPE_CHECKING:
    from . import DEPS, TEST_API

MAX_AGE_DAYS = 90
MAX_ERROR_RATIO = 0.1
RETRIES = 3

# The ACL audit this replaced made a similar number of calls and took ~17
# minutes for all four Fuchsia prefixes together. Kept below the builders'
# execution timeouts; scan_uploads.py also trips a per-prefix circuit breaker
# on consecutive failures so a degraded CIPD backend is reported via
# _check_scan rather than timing out the step.
SCAN_TIMEOUT_SECS = 50 * 60

# How many ended builds to search for the previous state. Builds that fail to
# scan don't save state, and finding none starts a new baseline that would
# hide anything uploaded meanwhile; for a daily builder this covers about two
# weeks of outage rather than builder_state's default of five builds.
STATE_LOOKBACK_BUILDS = 15

AUDIT_STEP_NAME = "audit cipd uploads"
TEST_STEP_NAME = "test scan_uploads.py"
SCAN_STEP_NAME = "scan cipd uploads"
ERRORS_STEP_NAME = "scan errors"
REGRESSIONS_STEP_NAME = "regressions"
UPLOADS_STEP_NAME = "manual uploads"

# The two lists kept in builder state under each prefix, in reporting order.
HUMAN = "human"
LEGACY = "legacy"
KINDS = (HUMAN, LEGACY)
KIND_NAMES = {HUMAN: "human", LEGACY: "legacy service account"}

# Keeps the build summary well under Buildbucket's size limit.
MAX_SUMMARY_REGRESSIONS = 20


@dataclass(frozen=True)
class Upload:
    """One package instance uploaded by a human or a legacy service account."""

    package: str
    instance_id: str
    registered_by: str
    registered_ts: int
    kind: str

    def format_line(self) -> str:
        date = datetime.datetime.fromtimestamp(
            self.registered_ts, datetime.UTC
        ).strftime("%Y-%m-%d")
        return (
            f"{self.instance_id} uploaded by {self.registered_by} on {date} "
            f"({KIND_NAMES[self.kind]})"
        )


@dataclass(frozen=True)
class Regression:
    """A package that joined one or both lists since the previous run."""

    package: str
    kinds: tuple[str, ...]
    uploads: tuple[Upload, ...]

    def format_line(self) -> str:
        kinds = ", ".join(KIND_NAMES[k] for k in self.kinds)
        uploaders = ", ".join(sorted({u.registered_by for u in self.uploads}))
        return f"{self.package} ({kinds}): {uploaders}"


@dataclass
class Audit:
    """What a scan turned into, compared against the previous run."""

    # Packages on each list per prefix; what gets saved for the next run.
    by_prefix: dict[str, dict[str, set[str]]]
    # Packages on each list across all prefixes, for summary totals.
    packages: dict[str, set[str]]
    # Every reportable upload found by this run, keyed by package.
    uploads: dict[str, list[Upload]]
    regressions: list[Regression]
    # Whether there was no previous state for any scanned prefix.
    baseline: bool
    # Packages that could not be queried and kept their previous membership.
    carried_over: list[str] = field(default_factory=list)

    def state(self) -> dict[str, dict[str, list[str]]]:
        return {
            prefix: {kind: sorted(self.by_prefix[prefix][kind]) for kind in KINDS}
            for prefix in sorted(self.by_prefix)
        }


class CipdUploadAuditApi(recipe_api.RecipeApi):
    """API for monitoring CIPD packages uploaded by hand.

    Packages should only be uploaded by builders, using service accounts that
    are dedicated to that purpose. This reports packages whose recent instances
    (last 10 within 90 days) were uploaded by a human or unallowlisted service
    account (`human`), or by one of the legacy service accounts that predate
    dedicated builder accounts (`legacy`).

    Regressions are tracked per package rather than per upload: a build fails
    only when a package joins the `human` or `legacy` list that was not on that
    list in the previous run. Once a package is on a list, further uploads of
    the same kind to it do not fail subsequent builds until its manual uploads
    age out of the 10-instance/90-day window, avoiding daily alert fatigue for
    packages or legacy builders that have not been migrated yet.

    Builder state is keyed by prefix (`{prefix: {human: [...], legacy: [...]}}`)
    so adding a prefix to `Options.prefixes` records a baseline for that prefix
    without flagging its existing packages. Other policy changes that alter
    what the saved state means should be paired with `$fuchsia/builder_state.purge`.
    """

    m: DEPS
    test_api: TEST_API

    def __call__(self, opts: Options) -> Audit:
        """Scans the configured prefixes and compares with the previous run."""
        if not opts.prefixes:
            raise self.m.step.StepFailure(
                "cipd_upload_audit: no prefixes configured; "
                "Options.prefixes must list the prefixes to audit"
            )

        with self.m.step.nest(AUDIT_STEP_NAME) as presentation:
            self.m.python3(
                TEST_STEP_NAME,
                [self.resource("scan_uploads_test.py")],
                infra_step=True,
            )
            previous = self.m.builder_state.fetch_previous_state(
                limit=STATE_LOOKBACK_BUILDS
            )
            scan = self._scan(opts.prefixes)
            self._check_scan(scan)
            audit = evaluate(scan, previous)
            self._present(presentation, audit)
            # Saved even when there are regressions, so that each one fails a
            # single build rather than every build until it ages out.
            self.m.builder_state.save(audit.state())
        return audit

    def raw_result(self, audit: Audit) -> result_pb.RawResult:
        """Turns an Audit into a RawResult with build status and summary."""
        lines: list[str] = []
        if audit.regressions:
            lines.append(
                f"{len(audit.regressions)} package(s) newly uploaded by a human "
                "or a legacy service account:"
            )
            lines.extend(
                f"* `{r.format_line()}`"
                for r in audit.regressions[:MAX_SUMMARY_REGRESSIONS]
            )
            if len(audit.regressions) > MAX_SUMMARY_REGRESSIONS:
                lines.append(
                    f"* ...and {len(audit.regressions) - MAX_SUMMARY_REGRESSIONS} "
                    "more; see the regressions step"
                )
            lines.append("")
        lines.append(
            f"Packages with manual uploads in the past {MAX_AGE_DAYS} days: "
            f"{len(audit.packages[HUMAN])} by humans, "
            f"{len(audit.packages[LEGACY])} by legacy service accounts."
        )
        if audit.baseline:
            lines.append("")
            lines.append(
                f"No previous state was found in the last {STATE_LOOKBACK_BUILDS} "
                "builds, so this run only records a baseline."
            )
        return result_pb.RawResult(
            status=common_pb.FAILURE if audit.regressions else common_pb.SUCCESS,
            summary_markdown="\n".join(lines),
        )

    def _scan(self, prefixes: Sequence[str]) -> dict[str, dict]:
        """Collects reportable uploads under each prefix in a single step.

        Returns the per-prefix results produced by resources/scan_uploads.py.
        """
        prefixes = list(prefixes)
        payload = {
            "cipd": str(self.m.cipd.executable),
            "prefixes": prefixes,
            "cutoff": self.m.time.time() - MAX_AGE_DAYS * 24 * 60 * 60,
            "retries": RETRIES,
        }
        step_result = self.m.python3(
            SCAN_STEP_NAME,
            [
                self.resource("scan_uploads.py"),
                "--input",
                self.m.json.input(payload),
                "--output",
                self.m.json.output(),
            ],
            infra_step=True,
            timeout=SCAN_TIMEOUT_SECS,
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.json.test_api
            ).output({"prefixes": {}}),
        )
        results = (step_result.json.output or {}).get("prefixes") or {}
        # Keep an entry per requested prefix, so a dropped prefix is reported
        # rather than disappearing from the audit.
        return {
            prefix: results.get(prefix) or {"list_error": "missing from scan output"}
            for prefix in prefixes
        }

    def _check_scan(self, scan: Mapping[str, dict]) -> None:
        """Gives up if any prefix was not scanned well enough to compare.

        Raising here skips saving state, so the next run compares against the
        last good scan rather than a partial one.
        """
        errors = [
            f"instances {e['package']}: {e['error']}"
            for result in scan.values()
            for e in result.get("errors") or []
        ]
        if errors:
            self.m.step.empty(
                ERRORS_STEP_NAME,
                status=self.m.step.WARNING,
                step_text=f"{len(errors)} package(s)",
                log_text=errors,
                log_name="errors",
                raise_on_failure=False,
            )

        problems = []
        for prefix in sorted(scan):
            result = scan[prefix]
            package_count = result.get("package_count") or 0
            error_count = len(result.get("errors") or [])
            if result.get("list_error"):
                problems.append(f"could not list {prefix}: {result['list_error']}")
            elif not package_count:
                problems.append(
                    f"{prefix} listed no packages; this usually means the audit "
                    "lost read access rather than that the prefix is empty"
                )
            elif error_count > MAX_ERROR_RATIO * package_count:
                problems.append(
                    f"could not query {error_count} of {package_count} packages "
                    f"under {prefix}"
                )
        if problems:
            raise self.m.step.InfraFailure("\n".join(problems))

    def _present(
        self,
        presentation: recipe_api.StepPresentation,
        audit: Audit,
    ) -> None:
        """Renders the audit result as steps and step text."""
        presentation.step_text = (
            f"{len(audit.packages[HUMAN])} human, "
            f"{len(audit.packages[LEGACY])} legacy service account, "
            f"{len(audit.regressions)} regression(s)"
        )
        if audit.carried_over:
            presentation.logs["carried over from previous state"] = audit.carried_over

        if audit.regressions:
            with self.m.step.nest(REGRESSIONS_STEP_NAME):
                for regression in audit.regressions:
                    kinds = ", ".join(KIND_NAMES[k] for k in regression.kinds)
                    self.m.step.empty(
                        _step_name(regression.package),
                        status=self.m.step.FAILURE,
                        step_text=f"newly uploaded by: {kinds}",
                        log_text=[u.format_line() for u in regression.uploads],
                        log_name="uploads",
                        raise_on_failure=False,
                    )

        if audit.uploads:
            with self.m.step.nest(UPLOADS_STEP_NAME):
                for package in sorted(audit.uploads):
                    uploads = audit.uploads[package]
                    self.m.step.empty(
                        _step_name(package),
                        status=self.m.step.WARNING,
                        step_text=f"{len(uploads)} upload(s)",
                        log_text=[u.format_line() for u in uploads],
                        log_name="uploads",
                        raise_on_failure=False,
                    )


def evaluate(
    scan: Mapping[str, dict],
    previous: Mapping[str, Mapping[str, Sequence[str]]],
) -> Audit:
    """Compares each prefix's scanned uploads against its previous state."""
    by_prefix: dict[str, dict[str, set[str]]] = {}
    packages: dict[str, set[str]] = {kind: set() for kind in KINDS}
    uploads: dict[str, list[Upload]] = {}
    carried_over: list[str] = []
    regressions: list[Regression] = []

    for prefix in sorted(scan):
        prefix_pkgs: dict[str, set[str]] = {kind: set() for kind in KINDS}
        for raw in scan[prefix].get("uploads") or []:
            kind = raw["kind"]
            upload = Upload(
                package=raw["package"],
                instance_id=raw.get("instance_id", ""),
                registered_by=raw.get("registered_by", ""),
                registered_ts=raw.get("registered_ts", 0),
                kind=kind,
            )
            uploads.setdefault(upload.package, []).append(upload)
            prefix_pkgs[kind].add(upload.package)

        prev_prefix = previous.get(prefix)
        if prev_prefix is not None:
            before = {kind: set(prev_prefix.get(kind) or []) for kind in KINDS}
            failed = sorted({e["package"] for e in scan[prefix].get("errors") or []})
            for package in failed:
                kinds = [kind for kind in KINDS if package in before[kind]]
                for kind in kinds:
                    prefix_pkgs[kind].add(package)
                if kinds:
                    carried_over.append(package)

            for package in sorted(prefix_pkgs[HUMAN] | prefix_pkgs[LEGACY]):
                kinds = tuple(
                    kind
                    for kind in KINDS
                    if package in prefix_pkgs[kind] and package not in before[kind]
                )
                if kinds:
                    regressions.append(
                        Regression(
                            package=package,
                            kinds=kinds,
                            uploads=tuple(uploads[package]),
                        )
                    )

        by_prefix[prefix] = prefix_pkgs
        for kind in KINDS:
            packages[kind].update(prefix_pkgs[kind])

    return Audit(
        by_prefix=by_prefix,
        packages=packages,
        uploads=uploads,
        regressions=regressions,
        baseline=not any(prefix in previous for prefix in scan),
        carried_over=carried_over,
    )


def _step_name(package: str) -> str:
    """Package names may contain dots, which the UI reads as step nesting."""
    return package.replace(".", "_")
