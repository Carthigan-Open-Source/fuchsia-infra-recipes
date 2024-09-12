# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import abc
import dataclasses
import re
from typing import Callable, List, Optional, Sequence, TypedDict, Union
from urllib.parse import urlparse

from recipe_engine import recipe_api

# A newline is required between the divider and the real footers. Otherwise the
# divider will be in the last paragraph of the commit message, which will break
# Gerrit commit-msg hooks that check for an existing Change-Id footer, and don't
# consider footers in the last paragraph if it contains any non-footer lines.
COMMIT_MESSAGE = """{prefix} {header}
{body}
{divider}

{comment_footers}"""

COMMIT_HEADER = """{project} {old}..{new} ({count} commits)"""
SINGLE_COMMIT_HEADER = """{project} {original_header}"""
SINGLE_COMMIT_BODY = """{original_body}
Original-Revision: {original_revision}"""

# These footers must be set for the roll_comment recipe to be able to comment
# on the rolled CLs.
COMMENT_FOOTERS = """Rolled-Repo: {repo}
Rolled-Commits: {old}..{new}"""

# If we're embedding the original commit message, prepend 'Original-' to lines
# which begin with these tags.
ESCAPE_TAGS = [
    "Bug:",
    "Fixed:",
    "Reviewed-on:",
]

# If we're embedding the original commit message, remove lines which contain
# these tags.
FILTER_TAGS = [
    "API-Review:",
    "Acked-by:",
    "Auto-Submit:",
    re.compile(r"\S*-Auto-Submit:"),
    "CC:",
    "Change-Id:",
    "Commit:",
    "Commit-Queue:",
    "Cq-Cl-Tag:",
    "Cq-Depend:",
    "CQ-Do-Not-Cancel-Tryjobs:",
    "Cq-Include-Trybots:",
    "Docs-Not-Needed:",
    "Lint:",
    "No-Equivalent-Builders:",
    "No-Presubmit:",
    "No-Tree-Checks: true",
    "No-Try: true",
    "Override-Tryjobs-For-Automation:",
    "Reviewed-by:",
    "Rolled-Commits:",
    "Rolled-Repo:",
    "Roller-URL:",
    "Signed-off-by:",
    "Testability-Review:",
    "Tested-by:",
]


class Account(TypedDict):
    name: str
    email: str


@dataclasses.dataclass
class Commit:
    hash: str
    message: str
    gerrit_host: Optional[str] = None  # E.g., "fuchsia".
    project: Optional[str] = None
    number: Optional[int] = None
    author: Optional[Account] = None

    @property
    def gerrit_url(self) -> Optional[str]:
        if not self.gerrit_host or not self.number:
            return None
        project_part = f"/c{self.project}/+/" if self.project else ""
        return f"https://{self.gerrit_host}{project_part}{self.number}"

    @property
    def label(self) -> str:
        """Short version of the hash, maybe with the change URL."""
        if url := self.gerrit_url:
            return f"{self.hash[:7]}:{url}"
        return self.hash[:7]

    @property
    def first_line(self) -> str:
        return self.message.splitlines()[0]

    def oneline(self) -> str:
        return f"{self.label} {self.first_line}"


def _match_tag(
    line: str,
    tag: Union[re.Pattern, str],
    i: Optional[int] = None,
) -> bool:
    if hasattr(tag, "match"):
        return bool(tag.match(line[i:]))
    return line.lower().startswith(tag.lower(), i)


def _sanitize_lines(
    lines: Sequence[str],
    *,
    escape_tags: Sequence[Union[str, re.Pattern]],
    filter_tags: Sequence[Union[str, re.Pattern]],
) -> List[str]:
    """Sanitize lines of a commit message.

    Prepend 'Original-' to lines which begin with escape_tags. Filter
    out lines which begin with filter_tags.
    """
    sanitized_lines = []
    for line in lines:
        lowercase_line = line.lower()
        # Rolls and relands contain the original commit message with each line
        # prefixed with "> " (likewise, a reland of a reland will contain
        # double-prefixed lines). Bugdroid disregards the prefix when finding
        # bugs to comment on, so to prevent it from adding comments for rolls
        # of revert/reland CLs, we should also escape >-prefixed tags.
        prefix_match = re.match(r"(> )*", line)
        tag_start = prefix_match.end()
        if any(_match_tag(line, tag, tag_start) for tag in escape_tags):
            line = prefix_match.group() + "Original-" + line[prefix_match.end() :]
        elif any(_match_tag(line, tag) for tag in filter_tags):
            continue
        sanitized_lines.append(line)
    return sanitized_lines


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
        escape_tags: Sequence[str] = tuple(ESCAPE_TAGS),
        filter_tags: Sequence[str] = tuple(FILTER_TAGS),
    ) -> str:
        pass  # pragma: no cover

    @abc.abstractmethod
    def message_footer(self, *, send_comment: bool) -> str:
        pass  # pragma: no cover


@dataclasses.dataclass
class Roll(BaseRoll):
    """Representation of an update to a submodule or other Git sub-project."""

    repo_url: str
    repo_short_name: str
    old_revision: str
    new_revision: str
    commits: List[Commit] = dataclasses.field(default_factory=list)

    def short_name(self) -> str:
        return self.repo_short_name

    def message_header(self, force_summary_version: bool = False) -> str:
        assert self.commits
        if len(self.commits) > 1 or force_summary_version:
            return COMMIT_HEADER.format(
                project=self.repo_short_name,
                old=self.old_revision[:7],
                new=self.new_revision[:7],
                count=len(self.commits),
            )

        return SINGLE_COMMIT_HEADER.format(
            project=self.repo_short_name,
            original_header=self.commits[0].message.splitlines()[0],
        )

    def message_body(
        self,
        *,
        force_summary_version: bool = False,
        escape_tags: Sequence[Union[str, re.Pattern]] = tuple(ESCAPE_TAGS),
        filter_tags: Sequence[Union[str, re.Pattern]] = tuple(FILTER_TAGS),
    ) -> str:
        assert self.commits
        if len(self.commits) > 1 or force_summary_version:
            return "\n" + "\n".join(x.oneline() for x in self.commits)

        message_lines = _sanitize_lines(
            self.commits[0].message.splitlines(),
            escape_tags=escape_tags,
            filter_tags=filter_tags,
        )

        return SINGLE_COMMIT_BODY.format(
            original_body="\n".join(message_lines[1:]),
            original_revision=self.commits[0].hash,
        )

    def message_footer(self, *, send_comment: bool) -> str:
        if not send_comment:
            return ""  # pragma: no cover

        return COMMENT_FOOTERS.format(
            # For some reason gitiles occasionally considers 7-character hashes for
            # fuchsia.git to be ambiguous, so we use longer ones here (see
            # http://b/148289050).
            old=self.old_revision[:14],
            new=self.new_revision[:14],
            repo=self.repo_url,
        )


class BackwardsRollError(recipe_api.InfraFailure):
    pass


class GitRepoRollerApi(recipe_api.RecipeApi):
    """GitRepoRollerApi provides logic for roller recipes."""

    Account = Account
    BackwardsRollError = BackwardsRollError
    BaseRoll = BaseRoll
    Roll = Roll

    def get_roll(
        self,
        repo_url: str,
        repo_short_name: str,
        old_rev: str,
        new_rev: str,
        gerrit_host: Optional[str] = None,
    ) -> Roll:
        if not gerrit_host:
            gerrit_host = self.m.gerrit.normalize_host(urlparse(repo_url).netloc)

        commit_lines = []

        log = self.m.gitiles.log(
            repo_url,
            f"{old_rev}..{new_rev}",
            step_name=f"log {repo_short_name}",
        )
        if not log:
            reason = (
                f"Detected backwards roll: expected {old_rev[:7]} to precede "
                f"{new_rev[:7]} in git history"
            )
            self.m.step.empty("detected backwards roll", step_text=reason)

            raise BackwardsRollError(reason)

        with self.m.step.nest("get gerrit change numbers"):
            roll = Roll(
                repo_url=repo_url,
                repo_short_name=repo_short_name,
                old_revision=old_rev,
                new_revision=new_rev,
            )
            for commit in log:
                cmt = Commit(
                    hash=commit["id"],
                    message=commit["message"],
                    author=commit["author"],
                )
                roll.commits.append(cmt)

                if gerrit_host:
                    cmt.gerrit_host = gerrit_host
                    step = self.m.gerrit.change_details(
                        f"change details for {cmt.label}",
                        commit["id"],
                        host=gerrit_host,
                        test_data=self.m.json.test_api.output({"_number": 12345}),
                        ok_ret=(0, 1),
                    )
                    if step.retcode == 0:
                        change = step.json.output
                        # url.path contains a leading '/'.
                        cmt.project = urlparse(repo_url).path
                        cmt.number = change["_number"]

                commit_lines.append(cmt.oneline())

        return roll

    def get_author_override(
        self,
        *rolls: Roll,
        domain_prefix: str = None,
    ) -> Optional[Account]:
        # If all the commits being rolled are by a single author, use that author's
        # name for the roll change, except with domain_prefix prepended onto the
        # email domain, so we don't truly attribute the change to the author.

        # Non-standard way of checking if things match because Account objects
        # are not hashable.

        # Set domain_prefix to the empty string to disable.
        if domain_prefix is None:
            project = self.m.buildbucket.build.builder.project
            project = project.removesuffix("-internal")
            project = project.replace("turquoise", "fuchsia")
            domain_prefix = f"{project}.infra.roller"

        authors = []
        for roll in rolls:
            for commit in roll.commits:
                if commit.author:
                    authors.append(commit.author)

        if not authors:
            return None  # pragma: no cover

        for author in authors:
            if author != authors[0]:
                return None

        author = authors[0]

        try:
            username, domain = author["email"].split("@")
        except ValueError:
            # Don't override the author if the committer email is invalid.
            # The commit email is user-configured and not guaranteed to be
            # well-formed.
            return None
        else:
            if domain_prefix:
                domain_prefix = f"{domain_prefix.rstrip('.')}."
            author["email"] = f"{username}@{domain_prefix or ''}{domain}"
            return author

    def format_commit_message(
        self,
        *rolls: BaseRoll,
        send_comment: bool,
        commit_divider: str = "",
        escape_tags: Sequence[Union[str, re.Pattern]] = tuple(ESCAPE_TAGS),
        filter_tags: Sequence[Union[str, re.Pattern]] = tuple(FILTER_TAGS),
        roll_prefix: str = "[roll] Roll",
        header_override: Optional[str] = None,
    ) -> str:
        if len(rolls) == 1:
            return COMMIT_MESSAGE.format(
                prefix=roll_prefix,
                header=header_override or rolls[0].message_header(),
                body=rolls[0].message_body(
                    escape_tags=escape_tags,
                    filter_tags=filter_tags,
                ),
                divider=commit_divider,
                comment_footers=rolls[0].message_footer(send_comment=send_comment),
            )

        header = ", ".join(roll.short_name() for roll in rolls) + "\n"
        if header_override:
            header = header_override  # pragma: no cover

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

        footer = []
        for roll in rolls:
            footer.append(roll.message_footer(send_comment=send_comment))

        raw_commit_message = COMMIT_MESSAGE.format(
            prefix=roll_prefix,
            header=header,
            body="\n".join(body),
            divider=commit_divider,
            comment_footers="\n".join(footer),
        ).strip()

        return re.sub(r"\n\n\n+", "\n\n", raw_commit_message)

    def resolve_new_revision(
        self,
        repo: str,
        default_ref: str,
        remotes_equivalent: Optional[Callable[[str, str], bool]] = None,
    ) -> str:
        """Resolve the revision to roll to.

        If the triggering gitiles_commit matches the repository, use that commit's
        revision. Otherwise, fall back to rolling to the `default_ref` (often the
        main branch).
        """

        if not remotes_equivalent:
            remotes_equivalent = lambda x, y: x == y

        input_commit = self.m.buildbucket.build.input.gitiles_commit
        gitiles_remote = f"https://{input_commit.host}/{input_commit.project}"
        if input_commit.id and remotes_equivalent(gitiles_remote, repo):
            return input_commit.id  # pragma nocover
        assert (
            default_ref
        ), "`default_ref` property is required when there's no input commit"
        return self.m.git.get_remote_branch_head(repo, default_ref)

    def normalize_remote(self, remote: str, base: str) -> str:
        """Convert relative paths to absolute paths.

        Support relative paths. If the top-level project is
        "https://pigweed.googlesource.com/ex/ample" then a submodule path of
        "./abc" maps to "https://pigweed.googlesource.com/ex/ample/abc" and
        "../abc" maps to "https://pigweed.googlesource.com/ex/abc". Minimal
        error-checking because git does most of these checks for us.

        Also converts sso to https.

        Args:
            remote (str): Submodule remote URL.
            base (str): Fully-qualified superproject remote URL.
        """
        if remote.startswith("."):
            remote = "/".join((base.rstrip("/"), remote.lstrip("/")))

            changes = 1
            while changes:
                changes = 0

                remote, n = re.subn(r"/\./", "/", remote)
                changes += n

                remote, n = re.subn(r"/[^/]+/\.\./", "/", remote)
                changes += n

        return self.m.sso.sso_to_https(remote)
