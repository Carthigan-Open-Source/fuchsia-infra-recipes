# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import abc
import re
from typing import Optional, Sequence, Union

from recipe_engine import recipe_api

# A newline is required between the divider and the real footers. Otherwise the
# divider will be in the last paragraph of the commit message, which will break
# Gerrit commit-msg hooks that check for an existing Change-Id footer, and don't
# consider footers in the last paragraph if it contains any non-footer lines.
COMMIT_MESSAGE = """{prefix} {header}

{body}
{divider}

{comment_footers}"""


class BaseRoll(abc.ABC):
    @abc.abstractmethod
    def short_name(self) -> str:
        pass  # pragma: no cover

    @abc.abstractmethod
    def message_header(self, force_summary_version: bool = False) -> str:
        pass  # pragma: no cover

    @abc.abstractmethod
    def message_body(
        self,
        *,
        force_summary_version: bool = False,
        escape_tags: Sequence[str] = None,
        filter_tags: Sequence[str] = None,
    ) -> str:
        pass  # pragma: no cover

    @abc.abstractmethod
    def message_footer(self, *, send_comment: bool) -> str:
        pass  # pragma: no cover

    @abc.abstractmethod
    def output_property(self) -> dict[str, str]:
        """Returns a dict with metadata about this roll."""
        pass  # pragma: no cover


class RollCommitMessageApi(recipe_api.RecipeApi):
    """RollCommitMessageApi provides logic for roller recipes."""

    BaseRoll = BaseRoll

    def format(
        self,
        *rolls: BaseRoll,
        send_comment: bool,
        commit_divider: str = "",
        escape_tags: Sequence[Union[str, re.Pattern]] = None,
        filter_tags: Sequence[Union[str, re.Pattern]] = None,
        roll_prefix: str = "[roll] Roll",
        header_override: Optional[str] = None,
        footers: Sequence[str] = (),
    ) -> str:
        if len(rolls) == 1:
            footer = [rolls[0].message_footer(send_comment=send_comment)]
            footer.extend(footers)

            raw_commit_message = COMMIT_MESSAGE.format(
                prefix=roll_prefix,
                header=(header_override or rolls[0].message_header()).rstrip(),
                body=rolls[0].message_body(
                    escape_tags=escape_tags,
                    filter_tags=filter_tags,
                ),
                divider=commit_divider,
                comment_footers="\n".join(footer),
            )
            return re.sub(r"\n\n\n+", "\n\n", raw_commit_message)

        header = ", ".join(roll.short_name() for roll in rolls) + "\n"
        if header_override:
            header = header_override + "\n"  # pragma: no cover

        body = []
        for roll in rolls:
            body.append(roll.message_header(force_summary_version=True).strip())
            body.append(
                roll.message_body(
                    force_summary_version=True,
                    escape_tags=escape_tags,
                    filter_tags=filter_tags,
                ).strip(),
            )
            body.append("\n")

        body.append("\n")

        footer = []
        for roll in rolls:
            if foot := roll.message_footer(send_comment=send_comment):
                footer.append(foot)
        footer.extend(footers)

        raw_commit_message = COMMIT_MESSAGE.format(
            prefix=roll_prefix,
            header=header,
            body="\n".join(body),
            divider=commit_divider,
            comment_footers="\n".join(footer),
        ).strip()

        return re.sub(r"\n\n\n+", "\n\n", raw_commit_message)
