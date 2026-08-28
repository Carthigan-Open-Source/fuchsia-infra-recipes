# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import dataclasses

from recipe_engine import config_types, recipe_api


@dataclasses.dataclass
class Bug:
    id: int
    link: str


class IssueTrackerApi(recipe_api.RecipeApi):
    """APIs for IssueTracker."""

    Bug = Bug

    BUG_LINK_PREFIX = "https://fxbug.dev/"

    def file_bug(
        self,
        step_name: str,
        summary: str,
        description: str,
        component_id: int,
        bug_link_prefix: str | None = None,
    ) -> Bug:
        """File a new bug.

        Args:
            step_name (str): Name of the step.
            summary (str): Summary (title) of the bug.
            description (str): Description of the bug.
            component_id (int): A component_id to attach.
            bug_link_prefix (str): URL prefix for bug link. Defaults to BUG_LINK_PREFIX.
        """
        args = [
            self._issuetracker_tool,
            "new-issue",
            "-summary",
            summary,
            "-description",
            description,
            "-component-id",
            component_id,
        ]
        step = self.m.step(
            step_name,
            args,
            stdout=self.m.json.output(),
            step_test_data=lambda: self.m.json.test_api.output_stream({"issueId": 605}),
        )
        prefix = (bug_link_prefix or self.BUG_LINK_PREFIX).rstrip("/")
        link = f"{prefix}/{int(step.stdout['issueId'])}"
        step.presentation.links["issuetracker link"] = link
        return Bug(id=step.stdout["issueId"], link=link)

    def mark_issue_as_fixed(
        self,
        step_name: str,
        issue_id: int,
        bug_link_prefix: str | None = None,
    ) -> Bug:
        """Mark a bug as fixed and close the bug.

        Args:
            step_name (str): Name of the step.
            issue_id (str): issue id of the bug to close
            bug_link_prefix (str): URL prefix for bug link. Defaults to BUG_LINK_PREFIX.
        """
        args = [
            self._issuetracker_tool,
            "mark-as-fixed",
            "-issue-id",
            issue_id,
        ]
        step = self.m.step(
            step_name,
            args,
            stdout=self.m.json.output(),
            step_test_data=lambda: self.m.json.test_api.output_stream({"issueId": 605}),
        )
        prefix = (bug_link_prefix or self.BUG_LINK_PREFIX).rstrip("/")
        link = f"{prefix}/{int(step.stdout['issueId'])}"
        step.presentation.links["issuetracker link"] = link
        return Bug(id=issue_id, link=link)

    @property
    def _issuetracker_tool(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/infra/issuetracker/${platform}",
        )
