# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import TYPE_CHECKING

from recipe_engine import config_types, recipe_api

if TYPE_CHECKING:  # pragma: no cover
    from . import DEPS


@dataclasses.dataclass
class CommitInfo:
    commit: str
    subject: str
    commit_msg: str = ""
    author: str = ""
    skip_reason: str = ""


class GitCherryPickApi(recipe_api.RecipeApi):
    """GitCherryPickApi provides logic for cherry-picking commits."""

    m: DEPS
    CommitInfo = CommitInfo

    def get_cherry_pairs(
        self,
        repo_path: config_types.Path,
        source_branch: str,
        dest_branch: str,
        included_in_branch: str | None = None,
        earliest_revision: str | None = None,
        check_everything: bool = False,
        should_skip: Callable[[CommitInfo], tuple[bool, str]] | None = None,
    ) -> tuple[list[CommitInfo], list[CommitInfo]]:
        """Find commits on a source branch to cherry-pick to a destination branch.

        Args:
            repo_path: Path to the local git repository checkout.
            source_branch: Branch containing commits to cherry-pick from.
            dest_branch: Branch to compare against for unpicked commits.
            included_in_branch: Optional branch that commits must already be
                present in (by ancestry, patch equivalence, or Change-Id) to be
                considered eligible for cherry-picking.
            earliest_revision: Optional revision to start considering commits
                from. If no commits are found in `git cherry`, falls back to
                picking this revision directly.
            check_everything: Whether to also include commits that `git cherry`
                marks as already having an equivalent in `dest_branch`.
            should_skip: Optional callback `CommitInfo -> (bool, str)`
                that returns a boolean indicating whether a commit should be
                skipped and a string with the skip reason.

        Returns:
            A tuple of `(valid_commits, skipped_commits)` where:
            - `valid_commits` is a list of `CommitInfo` objects to cherry-pick.
            - `skipped_commits` is a list of `CommitInfo` objects that were
              skipped, with `skip_reason` populated.
        """
        with self.m.context(cwd=repo_path):
            self.m.git.fetch("origin", refspec=source_branch)
            included_cherry_pairs = []
            if included_in_branch:
                self.m.git.fetch(
                    "origin",
                    refspec=included_in_branch,
                    step_name=f"git fetch {included_in_branch}",
                )
                included_cherry_pairs = self.m.git.cherry(
                    destination=f"origin/{included_in_branch}",
                    source=f"origin/{source_branch}",
                    limit=f"{earliest_revision}^" if earliest_revision else None,
                    verbose=True,
                    step_name=f"git cherry {included_in_branch}",
                )
            included_equivalent_commits = {
                pair.commit for pair in included_cherry_pairs if pair.has_equivalent
            }
            cherry_pairs = self.m.git.cherry(
                destination=f"origin/{dest_branch}",
                source=f"origin/{source_branch}",
                limit=f"{earliest_revision}^" if earliest_revision else None,
                verbose=True,
            )

            skipped_commits: list[CommitInfo] = []
            valid_commits: list[CommitInfo] = []
            for pair in cherry_pairs:
                if pair.has_equivalent and not check_everything:  # pragma: no cover
                    continue
                commit = pair.commit
                subject = pair.subject
                commit_msg = self.m.git.get_commit_message(
                    step_name=f"get commit message for {commit}",
                    commit=commit,
                    step_test_data=lambda: self.m.raw_io.test_api.stream_output_text(
                        "mock subject\n\nChange-Id: I123"
                    ),
                )
                if self.m.git.is_ancestor(
                    commit_1=commit,
                    commit_2=f"origin/{dest_branch}",
                    step_name=f"check if {commit} is in {dest_branch}",
                ):
                    skipped_commits.append(
                        CommitInfo(
                            commit=commit,
                            subject=subject,
                            commit_msg=commit_msg,
                            skip_reason=f"Is ancestor in {dest_branch}",
                        )
                    )
                    continue
                change_id = self.m.git.read_commit_footer(commit_msg, "Change-Id")
                if self._has_change_id_in_branch(commit, change_id, dest_branch):
                    skipped_commits.append(
                        CommitInfo(
                            commit=commit,
                            subject=subject,
                            commit_msg=commit_msg,
                            skip_reason=f"Change-Id in {dest_branch}",
                        )
                    )
                    continue
                if included_in_branch:
                    is_included = (
                        commit in included_equivalent_commits
                        or self.m.git.is_ancestor(
                            commit_1=commit,
                            commit_2=f"origin/{included_in_branch}",
                            step_name=f"check if {commit} is in {included_in_branch}",
                        )
                        or self._has_change_id_in_branch(
                            commit, change_id, included_in_branch
                        )
                    )
                    if not is_included:
                        skipped_commits.append(
                            CommitInfo(
                                commit=commit,
                                subject=subject,
                                commit_msg=commit_msg,
                                skip_reason=f"Not in {included_in_branch}",
                            )
                        )
                        continue

                author = self.m.git.get_author_email(
                    step_name=f"get author for {commit}",
                    commit=commit,
                )

                commit_info = CommitInfo(
                    commit=commit,
                    subject=subject,
                    commit_msg=commit_msg,
                    author=author,
                )

                if should_skip:
                    skip, skip_message = should_skip(commit_info)
                    if skip:
                        commit_info.skip_reason = skip_message
                        skipped_commits.append(commit_info)
                        continue

                valid_commits.append(commit_info)

            self.m.step.empty(
                "cherry-pick plan",
                step_text=f"Found {len(valid_commits)} commit(s) to cherry-pick. Skipping {len(skipped_commits)} commit(s).",
            )
            return valid_commits, skipped_commits

    def _has_change_id_in_branch(
        self, commit: str, change_id: str | None, branch: str
    ) -> bool:
        return bool(
            change_id
            and self.m.git(
                f"check change-id in {branch} for {commit[:7]}",
                "log",
                "-n",
                "1",
                "--format=%H",
                f"--grep=Change-Id: {change_id}",
                f"origin/{branch}",
                stdout=self.m.raw_io.output_text(),
            ).stdout.strip()
        )
