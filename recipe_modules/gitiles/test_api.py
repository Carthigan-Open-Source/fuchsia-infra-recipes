# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import Any

from recipe_engine import recipe_test_api


class GitilesTestApi(recipe_test_api.RecipeTestApi):
    def hash(self, *bases: str) -> str:
        return hashlib.sha1(":".join(bases).encode()).hexdigest()

    def log(
        self, step_name: str, *args: Any, **kwargs: Any
    ) -> recipe_test_api.TestData:
        commits = self.log_data(*args, **kwargs)
        return self.step_data(step_name, self.m.json.output(commits))

    def log_data(
        self,
        s: str,
        n: int = 3,
        add_change_id: bool = False,
        extra_footers: Mapping[str, str] | Sequence[tuple[str, str]] = (),
        committer_email: str | None = None,
    ) -> list[dict[str, Any]]:
        commits = []
        for i in range(n):
            commit = f"fake {s} hash {int(i)}"
            name = f"Fake {s}"
            email = committer_email or f"fake_{s}@fake_{int(i)}.email.com"

            message_lines = [f"fake {s} msg {int(i)}"]

            footers: list[tuple[str, str]] = []
            if isinstance(extra_footers, Mapping):
                footers.extend(extra_footers.items())
            else:
                footers.extend(extra_footers)
            if add_change_id:
                # Using commit from above as Change-Id, but removing whitespace
                # and possibly future punctuation.
                alphanumeric_only_commit = re.sub(r"\W+", "", commit)
                footers.append(("Change-Id", f"I{alphanumeric_only_commit}"))

            for key, value in sorted(footers):
                message_lines.append(f"{key}: {value}")

            commits.append(
                {
                    "id": self.hash(commit),
                    "tree": self.hash("tree", commit),
                    "parents": [self.hash("parent", commit)],
                    "author": {
                        "name": name,
                        "email": email,
                        "time": "Mon Jan 01 00:00:00 2015",
                    },
                    "committer": {
                        "name": name,
                        "email": email,
                        "time": "Mon Jan 01 00:00:00 2015",
                    },
                    "message": "\n".join(message_lines),
                    "tree_diff": [
                        {
                            "type": "add",
                            "old_id": 40 * "0",
                            "old_mode": 0,
                            "new_id": self.hash("file", f, commit),
                            "new_mode": 33188,
                            "new_path": f,
                        }
                        for f in [f"{chr(i + ord('a'))}.py"]
                    ],
                }
            )
        return commits

    def fetch(self, step_name: str, data: bytes) -> recipe_test_api.TestData:
        return self.step_data(step_name, stdout=self.m.raw_io.output(data))
