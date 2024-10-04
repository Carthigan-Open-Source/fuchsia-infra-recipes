# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import attr
import datetime
import enum

from recipe_engine import recipe_api

# The format used for the "date" field in HTTP responses from requests to the
# tree status page.
TREE_STATUS_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


class State(enum.Enum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"
    THROTTLED = "THROTTLED"
    MAINTENANCE = "MAINTENANCE"


@attr.s
class TreeStatus:
    state = attr.ib(type=str)
    date = attr.ib(type=datetime.datetime)
    # Unique ID of this status.
    key = attr.ib(type=str)
    message = attr.ib(type=str)
    username = attr.ib(type=str, default=None)

    @classmethod
    def from_dict(cls, **kwargs):
        """Create a TreeStatus from a dict, ignoring any unneeded values."""
        return cls(
            state=State(kwargs["generalState"]),
            date=datetime.datetime.strptime(
                kwargs["createTime"],
                TREE_STATUS_DATE_FORMAT,
            ),
            message=kwargs["message"],
            # The `name` will be in the form of `trees/{tree_name}/status/{key}`.
            key=kwargs["name"].split("/")[-1].strip(),
        )

    @property
    def open(self):
        return self.state in (State.OPEN, State.THROTTLED)


class TreeStatusApi(recipe_api.RecipeApi):

    TreeStatus = TreeStatus

    @property
    def _tree_status_script(self):
        return self.resource("tree_status.py")

    def get(self, tree_name, step_name="get current tree status"):
        """Get the current tree status.

        Args:
            tree_name (str): Name of the tree to get the status for.

        Returns:
            A `TreeStatus` corresponding to the current state of the tree.
        """
        cmd = [
            self._tree_status_script,
            "--tree-name",
            tree_name,
            "get",
        ]
        step = self.m.step(
            step_name,
            cmd,
            stdout=self.m.json.output(),
            step_test_data=lambda: self.test_api.status_step_data(
                tree_name=tree_name,
            ),
        )
        status = TreeStatus.from_dict(**step.stdout)
        step.presentation.step_text = status.state.value
        step.presentation.links[tree_name] = (
            f"https://ci.chromium.org/ui/labs/tree-status/{tree_name}"
        )
        return status

    def update(
        self,
        tree_name,
        message,
        state=None,
        last_status=None,
        step_name="update tree status",
    ):
        """Change the tree status text.

        Args:
            tree_name (str): Name of the tree to set the status for.
            message (str): Message to set as the tree status.
            state (str): The state of the tree as a single word (e.g. "CLOSED", "OPEN")
            last_status (TreeStatus or None): Only update the tree status if it
                has not changed since the specified status change.
        """
        # Collision checking *should* be handled by the tree status app itself,
        # but it doesn't do collision checking for status changes that use the
        # bot-specific endpoint (as opposed to the web UI form):
        # https://chromium.googlesource.com/infra/infra/+/09d53b324dd786b96d69c6cbb8ee6c389b22fd3f/appengine/chromium_status/appengine_module/chromium_status/status.py#426
        if last_status:
            current_status = self.get(
                tree_name=tree_name,
                step_name="check for tree status collision",
            )
            if current_status.key != last_status.key:
                raise self.m.step.StepFailure(
                    "collision detected between tree status changes"
                )
        cmd = [
            self._tree_status_script,
            "--tree-name",
            tree_name,
            "set",
            message,
        ]
        if state:
            cmd.extend(["--state", state])
        return self.m.step(step_name, cmd)
