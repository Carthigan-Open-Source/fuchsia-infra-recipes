# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import abc
import re
import textwrap
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia.utils import pluralize

if TYPE_CHECKING:
    from . import DEPS, TEST_API

# A newline is required between the divider and the real footers. Otherwise the
# divider will be in the last paragraph of the commit message, which will break
# Gerrit commit-msg hooks that check for an existing Change-Id footer, and don't
# consider footers in the last paragraph if it contains any non-footer lines.
COMMIT_MESSAGE = """{prefix} {header}

{body}
{divider}

{comment_footers}"""

CIPD_URL = "https://chrome-infra-packages.appspot.com/p/{package}/+/{version}"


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
        escape_tags: Sequence[str | re.Pattern] | None = None,
        filter_tags: Sequence[str | re.Pattern] | None = None,
    ) -> str:
        pass  # pragma: no cover

    @abc.abstractmethod
    def message_footer(self, *, send_comment: bool) -> str:
        pass  # pragma: no cover

    @abc.abstractmethod
    def output_property(self) -> dict[str, str]:
        """Returns a dict with metadata about this roll."""


class RollCommitMessageApi(recipe_api.RecipeApi):
    """RollCommitMessageApi provides logic for roller recipes."""

    m: DEPS
    test_api: TEST_API

    BaseRoll = BaseRoll

    def format(
        self,
        *rolls: BaseRoll,
        send_comment: bool,
        commit_divider: str = "",
        repos_using_commit_divider: dict[str, bool] | None = None,
        escape_tags: Sequence[str | re.Pattern] | None = None,
        filter_tags: Sequence[str | re.Pattern] | None = None,
        roll_prefix: str = "[roll] Roll",
        header_override: str | None = None,
        footers: Sequence[str] = (),
    ) -> str:
        if repos_using_commit_divider is None:
            repos_using_commit_divider = {roll.short_name(): True for roll in rolls}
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
                divider=commit_divider
                if repos_using_commit_divider.get(rolls[0].short_name(), False)
                else "",
                comment_footers="\n".join(footer),
            )
            return re.sub(r"\n\n\n+", "\n\n", raw_commit_message)

        header = ", ".join(dict.fromkeys(roll.short_name() for roll in rolls)) + "\n"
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
            divider=commit_divider
            if all(
                repos_using_commit_divider.get(roll.short_name(), False)
                for roll in rolls
            )
            else "",
            comment_footers="\n".join(footer),
        ).strip()

        return re.sub(r"\n\n\n+", "\n\n", raw_commit_message)

    def format_redacted(self, *rolls: Any, send_comment: bool) -> str:
        """Format a redacted roll commit message for git_roll_util.Roll objects.

        Reads only repo_short_name, repo_url, old_revision, new_revision, and
        len(commits) so internal commit messages, footers, and Gerrit CL details
        cannot leak.
        """
        summaries = [
            f"{roll.repo_short_name} {roll.old_revision[:7]}..{roll.new_revision[:7]} "
            f"({pluralize('commit', len(roll.commits))})"
            for roll in rolls
        ]
        if len(rolls) == 1:
            paragraphs = [f"[roll] Roll {summaries[0]}"]
        else:
            names = ", ".join(dict.fromkeys(roll.repo_short_name for roll in rolls))
            paragraphs = [f"[roll] Roll {names}", "\n".join(summaries)]

        if send_comment:
            # 14-char hashes avoid gitiles ambiguity in large repos (b/148289050).
            paragraphs.append(
                "\n".join(
                    f"Rolled-Repo: {roll.repo_url}\n"
                    f"Rolled-Commits: {roll.old_revision[:14]}..{roll.new_revision[:14]}"
                    for roll in rolls
                )
            )
        elif len(rolls) > 1:
            # Trailing newline keeps auto_roller's footers in a separate
            # paragraph when commit_message spans multiple lines.
            return "\n\n".join(paragraphs) + "\n"
        return "\n\n".join(paragraphs)

    def multi_packages(
        self,
        changed_packages: Sequence[dict[str, Any]],
        multiply: str = "",
        divider: str = "",
        extra_commit_message_content: str = "",
        title_packages: str = "",
        title_version: str = "",
        dry_run: bool = False,
    ) -> str:
        """Generate a commit message for multiple sets of rolling CIPD packages."""
        roller_string = self.m.buildbucket.builder_name.replace("-roller", "").replace(
            "-dryrun", ""
        )
        package_line = f"{{package}} {'old:{old}'} new:{{new}}"
        packages_with_urls = []

        def pkg_cmp(item: dict[str, Any]) -> str:
            return item["name"]

        for package in sorted(changed_packages, key=pkg_cmp):
            format_kwargs = {
                "package": package["name"],
                "new": self.m.cipd.make_link(
                    package=package["name"],
                    version=package["new_version"],
                ),
            }
            if package["old_version"]:
                format_kwargs["old"] = self.m.cipd.make_link(
                    package=package["name"],
                    version=package["old_version"],
                )
            packages_with_urls.append(package_line.format(**format_kwargs))

        title_fmt = "{prepend}[{type}] {type_descr} {roller} packages to {version}\n"
        commit_message_fmt = textwrap.dedent(
            """
            {packages}

            {extra_commit_message_content}
            {multiply}
            {divider}
            """
        )
        if dry_run:
            message_title = title_fmt.format(
                prepend="DO NOT SUBMIT ",
                type="dryrun",
                type_descr="Dry run",
                roller=title_packages,
                version=title_version,
            )
        else:
            message_title = title_fmt.format(
                prepend="",
                type="roll",
                type_descr="Roll",
                roller=title_packages,
                version=title_version,
            )

        if extra_commit_message_content:
            extra_commit_message_content = "\n" + extra_commit_message_content + "\n"
        message_body = commit_message_fmt.format(
            roller=roller_string,
            packages="\n".join(packages_with_urls),
            builder=self.m.buildbucket.builder_name,
            build_id=self.m.buildbucket.build.id,
            multiply=multiply,
            divider=divider,
            extra_commit_message_content=extra_commit_message_content,
        )

        return f"{message_title}{message_body}"

    def package(
        self,
        packages: Sequence[str],
        version: str,
        old_version: str | None = None,
        multiply: str = "",
        divider: str = "",
        extra_commit_message_content: str = "",
        dry_run: bool = False,
    ) -> str:
        """Generate a commit message for a set of rolling CIPD packages."""
        roller_string = self.m.buildbucket.builder_name.replace("-roller", "").replace(
            "-dryrun", ""
        )

        package_line = f"{{package}} {'old:{old}' if old_version else ''} new:{{new}}"
        packages_with_urls = []
        for package in sorted(packages):
            format_kwargs = {
                "new": self.m.cipd.make_link(package=package, version=version),
                "package": package,
            }
            if old_version:
                format_kwargs["old"] = self.m.cipd.make_link(
                    package=package,
                    version=old_version,
                )
            packages_with_urls.append(package_line.format(**format_kwargs))

        title_fmt = "{prepend}[{type}] {type_descr} {roller} packages to {version}\n"

        commit_message_fmt = textwrap.dedent(
            """
            {packages}

            From: {old_version}
            To: {version}
            {extra_commit_message_content}
            {multiply}
            {divider}
            """
        )

        if dry_run:
            message_title = title_fmt.format(
                prepend="DO NOT SUBMIT ",
                type="dryrun",
                type_descr="Dry run",
                roller=roller_string,
                version=version,
            )
        else:
            message_title = title_fmt.format(
                prepend="",
                type="roll",
                type_descr="Roll",
                roller=roller_string,
                version=version,
            )

        if extra_commit_message_content:
            extra_commit_message_content = "\n" + extra_commit_message_content + "\n"
        message_body = commit_message_fmt.format(
            roller=roller_string,
            packages="\n".join(packages_with_urls),
            old_version=old_version,
            version=version,
            builder=self.m.buildbucket.builder_name,
            build_id=self.m.buildbucket.build.id,
            multiply=multiply,
            divider=divider,
            extra_commit_message_content=extra_commit_message_content,
        )

        return f"{message_title}{message_body}"
