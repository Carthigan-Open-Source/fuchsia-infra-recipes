# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import dataclasses
import datetime
import enum
import re
from typing import TYPE_CHECKING, Any, cast

from recipe_engine import config_types, recipe_api, step_data

if TYPE_CHECKING:
    from . import DEPS, TEST_API

# The format used for the "date" field in HTTP responses from requests to the
# tree status page.
TREE_STATUS_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


class State(enum.Enum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"
    THROTTLED = "THROTTLED"
    MAINTENANCE = "MAINTENANCE"


@dataclasses.dataclass
class TreeStatus:
    state: State
    date: datetime.datetime
    # Unique ID of this status.
    key: str
    message: str
    username: str | None = None

    @classmethod
    def from_dict(cls, **kwargs: Any) -> TreeStatus:
        """Create a TreeStatus from a dict, ignoring any unneeded values."""
        # Trim the fractional part of the seconds. The %f modifier at the end of the
        # format string used by the strptime call only accepts six digits, but
        # sometimes the createTime value has more precision. We don't actually care
        # about sub-second precision anyway, so trim it even further than that to where
        # it's still largely human-readable.
        create_time = re.sub(r"(\.\d\d)\d+Z", r"\g<1>Z", kwargs["createTime"])
        return cls(
            state=State(kwargs["generalState"]),
            date=datetime.datetime.strptime(create_time, TREE_STATUS_DATE_FORMAT),
            message=kwargs["message"],
            # The `name` will be in the form of `trees/{tree_name}/status/{key}`.
            key=kwargs["name"].split("/")[-1].strip(),
        )

    @property
    def open(self) -> bool:
        return self.state in (State.OPEN, State.THROTTLED)


class TreeStatusApi(recipe_api.RecipeApi):
    m: DEPS
    test_api: TEST_API

    TreeStatus = TreeStatus

    @property
    def _tree_status_script(self) -> config_types.Path:
        return self.resource("tree_status.py")

    def get(
        self, tree_name: str, step_name: str = "get current tree status"
    ) -> TreeStatus:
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
            step_test_data=lambda: cast("TEST_API", self.test_api).status_step_data(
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
        tree_name: str,
        message: str,
        state: str | None = None,
        last_status: TreeStatus | None = None,
        step_name: str = "update tree status",
    ) -> step_data.StepData:
        """Change the tree status text.

        Args:
            tree_name (str): Name of the tree to set the status for.
            message (str): Message to set as the tree status.
            state (str): The state of the tree as a single word (e.g. "CLOSED", "OPEN")
            last_status (TreeStatus or None): Only update the tree status if it
                has not changed since the specified status change.
        """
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
