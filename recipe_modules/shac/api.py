# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import collections

from recipe_engine import recipe_api

from PB.go.fuchsia.dev.shac_project.shac.internal.sarif import sarif as sarif_pb2


class ShacApi(recipe_api.RecipeApi):
    def check(self, root, shac_path, revision):
        cmd = [
            shac_path,
            "check",
            # Run checks on all files, not just affected files. New static analysis
            # errors can appear in unaffected files on changes that affect shac
            # Starlark files or any scripts/tools that shac interfaces with, so it
            # can't be assumed that new findings can only show up in affected files.
            "--all",
            "--root",
            root,
            "--json-output",
            self.m.proto.output(sarif_pb2.Document, "JSONPB"),
        ]
        step = self.m.step(
            "shac check",
            self.m.resultdb.wrap(cmd),
            ok_ret=(0, 1),
            step_test_data=lambda: self.m.proto.test_api.output(sarif_pb2.Document()),
        )
        if step.retcode:
            step.presentation.status = self.m.step.FAILURE

        comments = collections.defaultdict(list)
        for run in step.proto.output.runs:
            check_name = run.tool.driver.name
            for result in run.results:
                # Schema:
                # https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#robot-comment-input
                comment = {
                    "robot_id": check_name,
                    "robot_run_id": f"{revision}/{check_name}",
                    "message": result.message.text,
                    "fix_suggestions": [
                        {
                            "description": fix.description.text,
                            "replacements": [
                                {
                                    "path": change.artifact_location.uri,
                                    "range": self._sarif_region_to_gerrit_range(
                                        repl.deleted_region,
                                        root.join(change.artifact_location.uri),
                                    ),
                                    "replacement": repl.inserted_content.text,
                                }
                                for change in fix.artifact_changes
                                for repl in change.replacements
                            ],
                        }
                        for fix in result.fixes
                    ],
                }
                if result.locations:
                    loc = result.locations[0].physical_location
                    path = loc.artifact_location.uri or "/COMMIT_MSG"
                    # If start_line equals 0, then the whole region is zeroes, which
                    # indicates the entire file. Gerrit applies the comment to the
                    # entire file if `range` is unset.
                    if loc.region.start_line > 0:
                        comment["range"] = self._sarif_region_to_gerrit_range(
                            loc.region, root.join(path)
                        )
                else:
                    path = "/PATCHSET_LEVEL"
                # TODO(olivernewman): Filter out comments from unaffected files.
                comment["path"] = path
                comments[path].append(comment)

        bb_input = self.m.buildbucket.build.input
        if comments and self.m.buildbucket_util.is_tryjob and bb_input.gerrit_changes:
            with self.m.context(cwd=root):
                changed_files = set(self.m.git.get_changed_files("list affected files"))

            # Filter out comments from unchanged files.
            comments = {
                path: c for path, c in comments.items() if path in changed_files
            }
            if comments:
                gerrit_change = bb_input.gerrit_changes[0]
                self.m.gerrit.set_review(
                    "send robot comments",
                    change_id=str(gerrit_change.change),
                    revision=str(gerrit_change.patchset),
                    host=gerrit_change.host,
                    robot_comments=comments,
                )

        if step.retcode:
            msg = "Checks failed"
            if comments:
                msg += ":\n\n"
                failed_checks = set(
                    c["robot_id"] for cmts in comments.values() for c in cmts
                )
                for check in sorted(failed_checks):
                    msg += f"- {check}"
            raise self.m.step.StepFailure(msg)

    def _sarif_region_to_gerrit_range(self, region, path):
        # If start_line is zero than all other fields are assumed to be zero, which
        # indicates the entire file.
        if region.start_line == 0:
            # Gerrit has no shortcut for regions that apply to the entire file, we
            # must read the whole file to determine what the end line and column
            # should be.
            lines = self.m.file.read_text(f"read {path}", path).split("\n")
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

        # SARIF uses 1-based line and column numbers, whereas Gerrit comment ranges
        # use 1-based line numbers but 0-based column numbers. Both use an exclusive
        # end column number.
        # https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#comment-range
        return {
            "start_line": region.start_line,
            "start_character": max(region.start_column - 1, 0),
            "end_line": end_line,
            "end_character": max(region.end_column - 1, 0),
        }
