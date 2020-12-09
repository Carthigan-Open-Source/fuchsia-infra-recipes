# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import attr
import datetime
import enum

from recipe_engine import recipe_api

# The format used for the "date" field in HTTP responses from requests to the
# tree status page.
TREE_STATUS_DATE_FORMAT = "%Y-%m-%d %H:%M:%S.%f"


class State(enum.Enum):
    OPEN = "open"
    CLOSED = "closed"
    THROTTLED = "throttled"
    MAINTENANCE = "maintenance"


@attr.s
class TreeStatus(object):
    state = attr.ib(type=str)
    date = attr.ib(type=datetime.datetime)

    @classmethod
    def from_dict(cls, general_state, date, **_):
        """Create a TreeStatus from a dict, ignoring any unneeded values."""
        return cls(
            state=State(general_state),
            date=datetime.datetime.strptime(date, TREE_STATUS_DATE_FORMAT),
        )

    @property
    def open(self):
        return self.state in (State.OPEN, State.THROTTLED)


class TreeStatusApi(recipe_api.RecipeApi):
    @property
    def _tree_status_script(self):
        return self.resource("tree_status.py")

    def get(self, hostname):
        """Get the current tree status.

        Args:
            hostname (str): Hostname of the tree status page.

        Returns:
            A `TreeStatus` corresponding to the current state of the tree.
        """
        step = self.m.python(
            "get current tree status",
            self._tree_status_script,
            [hostname, "get"],
            stdout=self.m.json.output(),
            step_test_data=lambda: self.m.json.test_api.output_stream(
                {"general_state": State.OPEN.value, "date": "2020-12-01 23:07:06.234"}
            ),
        )
        status = TreeStatus.from_dict(**step.stdout)
        step.presentation.step_text = status.state.value
        step.presentation.links[hostname] = "https://%s" % hostname
        return status

    def close_tree(self, hostname, password, message):
        """Close the tree.

        Args:
            hostname (str): Hostname of the tree status page.
            password (str): Password for the service account to access the
                tree status page.
            message (str): Message to set as the tree status.
        """
        return self.m.python(
            "close tree",
            self._tree_status_script,
            [
                hostname,
                "set",
                message,
                "--username",
                self.m.buildbucket.builder_name,
                "--password",
                password,
            ],
        )
