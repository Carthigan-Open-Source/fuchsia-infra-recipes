# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import collections
import dataclasses
import functools
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, cast

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.go.chromium.org.luci.common.proto.findings import findings as findings_pb
from PB.go.fuchsia.dev.shac_project.shac.internal.sarif import sarif as sarif_pb2

if TYPE_CHECKING:
    from . import DEPS

# Keep in sync with the Aye-Aye configs; see http://cl/744779279.
#
# Every finding category must be registered in the Aye-Aye configs in google3.
# Rather than requiring that every new shac check have a corresponding category,
# which would make it much more annoying to introduce new shac checks, we use a
# hardcoded category and include the check name in the finding message.
FINDINGS_CATEGORY = "fuchsia_shac"
COMMIT_MSG_PATH = "/COMMIT_MSG"


@dataclasses.dataclass(order=True, frozen=True)
class ShacFindings:
    findings: list[findings_pb.Finding]
    errors_by_check: dict[str, list[str]]
    override_to_fail: bool = False


class ShacApi(recipe_api.RecipeApi):
    m: DEPS

    def _resultdb_wrap(self, cmd: list[Any], *args: Any, **kwargs: Any) -> list[Any]:
        if self.m.resultdb.enabled:
            return self.m.resultdb.wrap(cmd, *args, **kwargs)
        return cmd  # pragma: no cover

    def check(
        self,
        root: config_types.Path,
        shac_path: config_types.Path,
        runtime_vars: dict[str, str] | None = None,
        show_repro_cmd: bool = True,
        emit_comments: bool = True,
        test_id_prefix: str | None = None,
        all_files: bool = True,
        diff_base: str | None = None,
    ) -> None:
        """Runs `shac check` and uploads results to ResultDB and Gerrit.

        Args:
            root (Path): Path to the root of the repository to analyze.
            shac_path (Path): Path to a shac executable to use.
            runtime_vars (dict): Runtime variables to pass into shac.
            show_repro_cmd (bool): Whether to show `shac` local repro command in the
              step UI.
            emit_comments (bool): Whether to emit comments to Gerrit.
            test_id_prefix (str): Optional prefix to add to ResultDB test IDs.
            all_files (bool): Whether to pass --all to run on all files instead of
              only affected files.
            diff_base (str): Optional git revision to pass via `--diff-base`.
        """
        cmd = [
            shac_path,
            "check",
            "--json-output",
            # Don't log the SARIF output: with `--all` it includes full
            # replacement text for every pre-existing formatter finding, which
            # can add up to 100+ MB that takes minutes to stream to LogDog.
            self.m.proto.output(
                sarif_pb2.Document, self.m.proto.JSONPB, add_json_log=False
            ),
        ]
        repro_cmd = [
            "shac",
            "check",
        ]
        common_args = []
        if all_files:
            # Run checks on all files, not just affected files. New static
            # analysis errors can appear in unaffected files on changes that
            # affect shac Starlark files or any scripts/tools that shac
            # interfaces with, so it can't be assumed that new findings can only
            # show up in affected files.
            common_args.append("--all")
        if diff_base:
            common_args.append(f"--diff-base={diff_base}")

        cmd.extend(self._var_args(runtime_vars))
        cmd.extend(common_args)
        repro_cmd.extend(common_args)

        # Set the working directory via api.context instead of via shac's -C
        # flag in case the executable specified by `shac_path` is actually a
        # wrapper script with logic that assumes it's run from within the
        # checkout root.
        with self.m.context(cwd=root):
            step = self.m.step(
                "shac check",
                self._resultdb_wrap(
                    cmd,
                    require_build_inv=False,
                    test_id_prefix=test_id_prefix,
                ),
                ok_ret=(0, 1),
                step_test_data=lambda: cast(
                    recipe_test_api.RecipeTestApi, self.m.proto.test_api
                ).output(sarif_pb2.Document()),
            )
        if show_repro_cmd:
            step.presentation.step_text = (
                f"Run `{' '.join(repro_cmd)}` to reproduce locally."
            )
        if step.retcode:
            step.presentation.status = self.m.step.FAILURE
            if not step.proto.output:  # pragma: no cover
                # Some internal error must have happened that caused the checks
                # to fail fatally in such a way that they didn't even report
                # results.
                raise self.m.step.StepFailure("Checks failed")

        override_to_fail = False
        with self.m.step.nest("report shac findings"):
            shac_findings = self._convert_findings(step.proto.output, root)
            findings = shac_findings.findings
            errors_by_check = shac_findings.errors_by_check
            override_to_fail = shac_findings.override_to_fail
            if emit_comments and self.m.buildbucket.build.input.gerrit_changes:
                self.m.findings.upload_findings(
                    [
                        f
                        for f in findings
                        # The only point of uploading findings is to add Gerrit
                        # comments, but no comments will be added for unchanged
                        # files anyway, so filter them out.
                        if self._finding_has_changed_file(f, root)
                    ]
                )

        if not step.retcode and not override_to_fail:
            return

        msg = "Checks failed"
        if errors_by_check:
            msg += ":\n\n"
        for check, errors in sorted(errors_by_check.items()):
            msg += f"- {check}\n"
            max_errors_to_show = 10
            to_hide = len(errors) - max_errors_to_show
            if to_hide > 1:
                errors[max_errors_to_show:] = [f"({to_hide} more errors)"]
            for err in errors:
                msg += f"  - {err}\n"

        raise self.m.step.StepFailure(msg)

    def _convert_findings(
        self, doc: sarif_pb2.Document, root: config_types.Path
    ) -> ShacFindings:
        findings = []
        # Mapping from check name to list of error messages.
        errors_by_check = collections.defaultdict(list)

        gerrit_change_ref = None
        if changes := self.m.buildbucket.build.input.gerrit_changes:
            cl = changes[0]
            gerrit_change_ref = findings_pb.Location.GerritChangeReference(
                host=cl.host,
                project=cl.project,
                change=cl.change,
                patchset=cl.patchset,
            )

        # Pre-compute changed files for easier recipe testing and more
        # consistent step ordering.
        self._changed_files(root)
        override_to_fail = False

        head_commit: str | None = None

        for run in doc.runs:
            check_name = run.tool.driver.name
            for result in run.results:
                is_current_commit = True
                commit_hash = None
                path = ""
                loc = None
                original_start_line = 0
                if result.locations:
                    loc = result.locations[0].physical_location
                    path = loc.artifact_location.uri
                    if path == COMMIT_MSG_PATH:
                        assert "commit" in loc.artifact_location.properties, (
                            "path=/COMMIT_MSG but no 'commit' property was emitted to specify which commit"
                        )
                        commit_hash = loc.artifact_location.properties["commit"]
                        if head_commit is None:
                            with self.m.context(cwd=root):
                                head_commit = self.m.git.rev_parse("HEAD")
                        # Commit message findings are only actionable in Gerrit
                        # if they apply to the most recent commit in the branch.
                        # We must determine if the finding's commit is the HEAD
                        # commit so we can skip uploading findings for older
                        # commits.
                        if commit_hash != head_commit:
                            is_current_commit = False

                effective_level = result.level
                msg = result.message.text.splitlines()[0]

                if not is_current_commit:
                    # Gerrit cannot display inline comments for older commit messages,
                    # so we avoid generating a finding. However, we still append to
                    # `errors_by_check` to ensure the overall step fails.
                    if effective_level == "error":
                        assert loc is not None and isinstance(commit_hash, str)
                        path_display = f"{COMMIT_MSG_PATH} ({commit_hash[:8]})"
                        line = (
                            f"({loc.region.start_line})"
                            if loc.region.start_line
                            else ""
                        )
                        errors_by_check[check_name].append(
                            f"`{path_display}{line}`: {msg}"
                        )
                    continue

                finding = findings_pb.Finding(
                    category=FINDINGS_CATEGORY,
                    message=f"{check_name}: {result.message.text}",
                )
                findings.append(finding)

                if gerrit_change_ref:
                    finding.location.gerrit_change_ref.CopyFrom(gerrit_change_ref)

                if loc:
                    finding.location.file_path = (
                        path or self.m.findings.COMMIT_MESSAGE_FILE_PATH
                    )
                    # If start_line equals 0, then the whole region is zeroes, which
                    # indicates the entire file. Gerrit applies the comment to the
                    # entire file if `range` is unset.
                    original_start_line = loc.region.start_line
                    if loc.region.start_line > 0:
                        region = sarif_pb2.Region()
                        region.CopyFrom(loc.region)
                        if path == COMMIT_MSG_PATH:
                            # The SARIF file evaluates the raw commit message as starting
                            # at line 1, but Gerrit's file viewer offsets the body by 6
                            # lines of auto-generated headers. We apply this offset so
                            # the comment appears on the correct line in the UI.
                            commit_msg_header_lines = 6
                            region.start_line += commit_msg_header_lines
                            if region.end_line > 0:
                                region.end_line += commit_msg_header_lines

                        finding.location.range.CopyFrom(
                            self._sarif_region_to_finding_range(path, region, root)
                        )
                else:
                    finding.location.file_path = (
                        self.m.findings.PATCHSET_LEVEL_FILE_PATH
                    )

                effective_level = result.level
                override_to_fail_msg = None

                # If the finding is for file that was altered in the current
                # change, we check whether there are any labels for the finding
                # that if omitted cause the check to fail and the finding to be
                # upgraded to an error.
                if self._finding_has_changed_file(finding, root):
                    override_to_fail_msg = self._fail_if_missing_label(result)
                    if override_to_fail_msg:
                        override_to_fail = True
                        effective_level = "error"
                        finding.message += "\n" + override_to_fail_msg

                finding.severity_level = {
                    "note": findings_pb.Finding.SEVERITY_LEVEL_INFO,
                    "warning": findings_pb.Finding.SEVERITY_LEVEL_WARNING,
                    "error": findings_pb.Finding.SEVERITY_LEVEL_ERROR,
                }[effective_level]

                # Error findings fail presubmit, so show them even on unchanged
                # lines of modified files. Keep warnings/notices filtered to
                # changed hunks to avoid surfacing pre-existing lint issues from
                # whole-file checks run under `--all`.
                finding.show_on_unchanged_lines = effective_level == "error"

                if effective_level == "error":
                    # Only include the first line of the message, other lines
                    # will mess up formatting of the build summary.
                    line = f"({original_start_line})" if original_start_line else ""
                    override_str = (
                        " " + override_to_fail_msg if override_to_fail_msg else ""
                    )
                    errors_by_check[check_name].append(
                        f"`{finding.location.file_path}{line}`: {msg}{override_str}"
                    )

                finding.fixes.extend(
                    self._convert_fixes(result.fixes, root, gerrit_change_ref)
                )

        return ShacFindings(
            findings, errors_by_check, override_to_fail=override_to_fail
        )

    def _convert_fixes(
        self,
        sarif_fixes: Sequence[sarif_pb2.Fix],
        root: config_types.Path,
        gerrit_change_ref: findings_pb.Location.GerritChangeReference | None,
    ) -> list[findings_pb.Fix]:
        fixes = []
        for sarif_fix in sarif_fixes:
            fix = findings_pb.Fix(description=sarif_fix.description.text)
            fixes.append(fix)
            for change in sarif_fix.artifact_changes:
                for shac_repl in change.replacements:
                    location = findings_pb.Location(
                        file_path=change.artifact_location.uri,
                        range=self._sarif_region_to_finding_range(
                            change.artifact_location.uri,
                            shac_repl.deleted_region,
                            root,
                        ),
                    )
                    if gerrit_change_ref:
                        location.gerrit_change_ref.CopyFrom(gerrit_change_ref)
                    fix.replacements.append(
                        findings_pb.Fix.Replacement(
                            location=location,
                            new_content=shac_repl.inserted_content.text,
                        )
                    )
        return fixes

    def _sarif_region_to_finding_range(
        self,
        path: str,
        region: sarif_pb2.Region,
        root: config_types.Path,
    ) -> findings_pb.Location.Range:
        # If start_line is zero than all other fields are assumed to be zero, which
        # indicates the entire file.
        #
        # Only compute the entire file if we're going to be emitting a Gerrit
        # finding, i.e. the path is in _changed_files.
        if region.start_line == 0 and path in self._changed_files(root):
            # Gerrit has no shortcut for regions that apply to the entire file, we
            # must read the whole file to determine what the end line and column
            # should be.
            lines = self._read_file_lines(root, path)
            region = sarif_pb2.Region(
                start_line=1,
                start_column=1,
                end_line=len(lines),
                end_column=len(lines[-1]) + 1,
            )

        end_line = region.end_line
        if end_line == 0:
            # SARIF output may omit `end_line` if equal to `start_line`, but
            # Gerrit requires it.
            end_line = region.start_line
        if region.end_column == 0:
            # end_col==0 indicates that the region goes to the end of a line,
            # but Gerrit requires that the region specify up to the start of the
            # next line.
            end_line += 1

        # SARIF uses 1-based line and column numbers, whereas finding ranges use
        # 1-based line numbers but 0-based column numbers. Both use an exclusive
        # end column number.
        # https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#comment-range
        return findings_pb.Location.Range(
            start_line=region.start_line,
            start_column=max(region.start_column - 1, 0),
            end_line=end_line,
            end_column=max(region.end_column - 1, 0),
        )

    @functools.lru_cache
    def _changed_files(self, root: config_types.Path) -> set[str]:
        changes = self.m.buildbucket.build.input.gerrit_changes
        if not self.m.buildbucket_util.is_tryjob or not changes:
            return set()

        cl = changes[0]

        with self.m.step.nest("get changed files"), self.m.context(cwd=root):
            remotes = self.m.git.get_remotes()
            remotes = [r for r in remotes if r.name == "origin"]
            assert remotes, "no remote with name 'origin'"

            remote = remotes[0].url
            gerrit_host = self.m.gerrit.host_from_remote_url(remote)

            gerrit_project = self.m.gerrit.project_from_remote_url(remote)
            if (cl.host, cl.project) != (gerrit_host, gerrit_project):
                # Don't consider any files to have changed if the repo being checked
                # is not the same repo that the pending change is in.
                return set()

            return set(self.m.git.get_changed_files())

    def _finding_has_changed_file(
        self, finding: findings_pb.Finding, root: config_types.Path
    ) -> bool:
        return finding.location.file_path.startswith(
            "/"
        ) or finding.location.file_path in self._changed_files(root)

    @functools.lru_cache(maxsize=100)
    def _read_file_lines(self, root: config_types.Path, path: str) -> list[str]:
        return self.m.file.read_text(f"read {path}", root / path).split("\n")

    def _fail_if_missing_label(self, result: sarif_pb2.Result) -> str | None:
        changes = self.m.buildbucket.build.input.gerrit_changes
        if not self.m.buildbucket_util.is_tryjob or not changes:
            return None

        property_name = "fail_if_missing_label"
        if not result.properties or property_name not in result.properties:
            return None

        needed_label = result.properties[property_name]
        if not isinstance(needed_label, str) or not needed_label:
            return f"Invalid label provided for {property_name}"

        change = changes[0]
        labels = self._gerrit_labels(change)
        if "approved" not in labels.get(needed_label, {}):
            return f"Label `{needed_label}` needs approval vote"

        return None

    def _gerrit_labels(self, gerrit_change: common_pb2.GerritChange) -> dict[str, Any]:
        """Fetches the labels of a Gerrit change.

        Returns:
          A dictionary representing the current labels and their metadata.
        """
        return self._fetch_gerrit_labels(
            gerrit_change.host, gerrit_change.project, gerrit_change.change
        )

    @functools.lru_cache
    def _fetch_gerrit_labels(
        self, host: str, project: str, change: int
    ) -> dict[str, Any]:
        details = self.m.gerrit.change_details(
            name="get labels",
            change_id=f"{project}~{change}",
            host=host,
            query_params=[
                "CURRENT_REVISION",
                "LABELS",
            ],
        ).json.output
        return details.get("labels", {})

    def test(
        self,
        root: config_types.Path,
        shac_path: config_types.Path,
        runtime_vars: dict[str, str] | None = None,
    ) -> None:
        """Runs `shac test` to execute the repo's `*_test.star` Starlark tests.

        Args:
            root (Path): Path to the root of the repository to test.
            shac_path (Path): Path to a shac executable to use.
            runtime_vars (dict): Runtime variables to pass into shac.
        """
        cmd = [
            shac_path,
            "test",
            "--quiet",
            "--json-output",
            self.m.json.output(),
            *self._var_args(runtime_vars),
        ]

        # Use api.context instead of -C for the same reason as in check().
        with self.m.context(cwd=root):
            step = self.m.step(
                "shac test",
                cmd,
                ok_ret=(0, 1),
                step_test_data=lambda: cast(
                    recipe_test_api.RecipeTestApi, self.m.json.test_api
                ).output([]),
            )
        step.presentation.step_text = "Run `shac test` to reproduce locally."
        if not step.retcode:
            return

        step.presentation.status = self.m.step.FAILURE
        # On failure, shac only writes JSON output if at least one test failed,
        # so a missing output means something went wrong before running tests,
        # e.g. a Starlark syntax error or no test files found.
        results = step.json.output
        if not results:
            raise self.m.step.StepFailure(
                "shac test failed before running tests; see the step's stdout "
                "for details"
            )

        failures = [r for r in results if r["status"] == "FAIL"]
        noun = "test" if len(failures) == 1 else "tests"
        msg = f"{len(failures)} shac {noun} failed:\n\n"
        max_failures_to_show = 10
        to_hide = len(failures) - max_failures_to_show
        if to_hide > 1:
            failures = failures[:max_failures_to_show]
        for r in failures:
            msg += f"- {r['file']}:{r['name']}: {r['error']}\n"
        if to_hide > 1:
            msg += f"- ({to_hide} more)\n"
        raise self.m.step.StepFailure(msg)

    def _var_args(self, runtime_vars: dict[str, str] | None) -> list[str]:
        args = []
        for k, v in sorted((runtime_vars or {}).items()):
            assert isinstance(k, str), f"runtime var keys must be strings: {k!r}"
            assert isinstance(v, str), f"runtime var values must be strings: {v!r}"
            args.extend(["--var", f"{k}={v}"])
        return args
