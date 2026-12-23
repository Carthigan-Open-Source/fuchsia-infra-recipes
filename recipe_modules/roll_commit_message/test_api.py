# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from recipe_engine import recipe_test_api

from RECIPE_MODULES.fuchsia.roll_commit_message import api as roll_commit_message_api


class Roll(roll_commit_message_api.BaseRoll):
    def __init__(
        self,
        short_name: str,
        header: str,
        body: str,
        footer: str,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._short_name = short_name
        self._header = header
        self._body = body
        self._footer = footer

    def short_name(self) -> str:
        return self._short_name

    def message_header(
        self,
        force_summary_version: bool = False,  # noqa: ARG002
    ) -> str:
        return self._header

    def message_body(
        self,
        *,
        force_summary_version: bool = False,  # noqa: ARG002
        escape_tags: Sequence[str | re.Pattern] | None = None,  # noqa: ARG002
        filter_tags: Sequence[str | re.Pattern] | None = None,  # noqa: ARG002
    ) -> str:
        return self._body

    def message_footer(self, *, send_comment: bool) -> str:
        del send_comment
        return self._footer

    def output_property(self) -> dict[str, str]:
        return {"short_name": self.short_name()}


class RollCommitMessageTestApi(recipe_test_api.RecipeTestApi):
    Roll = Roll
