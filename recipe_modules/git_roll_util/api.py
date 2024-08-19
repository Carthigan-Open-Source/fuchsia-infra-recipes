# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import re
from typing import Callable, List, Optional, Sequence, Tuple, TypedDict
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
    "CC:",
    "Change-Id:",
    "Commit-Queue:",
    "Fuchsia-Auto-Submit:",
    "Lint:",
    "Reviewed-by:",
    "Signed-off-by:",
    "Testability-Review:",
    "Tested-by:",
]


class AuthorOverride(TypedDict):
    name: str
    email: str


class GitRepoRollerApi(recipe_api.RecipeApi):
    """GitRepoRollerApi provides logic for roller recipes."""

    AuthorOverride = AuthorOverride

    def get_commit_message_and_author(
        self,
        repo_url: str,
        repo_short_name: str,
        old_rev: str,
        new_rev: str,
        gerrit_host: str,
        send_comment: bool,
        commit_divider: str = "",
        *,
        escape_tags: Sequence[str] = tuple(ESCAPE_TAGS),
        filter_tags: Sequence[str] = tuple(FILTER_TAGS),
        domain_prefix: str = "fuchsia.infra.roller",
        roll_prefix: str = "[roll] Roll",
    ) -> Tuple[str, Optional[AuthorOverride]]:
        commit_lines = []

        log = self.m.gitiles.log(repo_url, f"{old_rev}..{new_rev}", step_name="log")
        if not log:
            self.m.step.empty(
                "detected backwards roll",
                step_text=f"expected {old_rev[:7]} to precede {new_rev[:7]} in git history",
                status=self.m.step.INFRA_FAILURE,
            )

        with self.m.step.nest("get gerrit change numbers"):
            for commit in log:
                commit_label = commit["id"][:7]

                if gerrit_host:
                    step = self.m.gerrit.change_details(
                        f"change details for {commit_label}",
                        commit["id"],
                        host=gerrit_host,
                        test_data=self.m.json.test_api.output({"_number": 12345}),
                        ok_ret=(0, 1),
                    )
                    if step.retcode == 0:
                        change = step.json.output
                        # url.path contains a leading '/'.
                        project_repo = urlparse(repo_url).path
                        commit_label = f"{commit_label}:https://{gerrit_host}/c{project_repo}/+/{str(change['_number'])}"
                commit_lines.append(
                    f"{commit_label} {commit['message'].splitlines()[0]}"
                )

        # If we're rolling a single change, replace the roll header and body with
        # a sanitized version of the original change's commit message.
        if len(log) == 1:
            commit = log[0]
            message_lines = commit["message"].splitlines()
            message_lines = self._sanitize_lines(
                message_lines,
                escape_tags=escape_tags,
                filter_tags=filter_tags,
            )
            header = SINGLE_COMMIT_HEADER.format(
                project=repo_short_name,
                original_header=message_lines[0],
            )
            body = SINGLE_COMMIT_BODY.format(
                original_body="\n".join(message_lines[1:]),
                original_revision=commit["id"],
            )
        else:
            header = COMMIT_HEADER.format(
                project=repo_short_name,
                old=old_rev[:7],
                new=new_rev[:7],
                count=len(log),
            )
            body = "\n" + "\n".join(commit_lines)

        comment_footers = ""
        if send_comment:
            comment_footers = COMMENT_FOOTERS.format(
                # For some reason gitiles occasionally considers 7-character hashes for
                # fuchsia.git to be ambiguous, so we use longer ones here (see
                # http://b/148289050).
                old=old_rev[:14],
                new=new_rev[:14],
                repo=repo_url,
            )

        message = COMMIT_MESSAGE.format(
            prefix=roll_prefix,
            header=header,
            body=body,
            divider=commit_divider,
            comment_footers=comment_footers,
        )

        # If we're rolling a single commit, override the author with the original
        # change's author, except with the domain prefix prepended onto the email
        # domain, so we don't truly attribute the change to the author.
        author_override: Optional[AuthorOverride] = None
        if len(log) == 1:
            author_override = log[0]["author"]
            try:
                username, domain = author_override["email"].split("@")
            except ValueError:
                # Don't override the author if the committer email is invalid.
                # The commit email is user-configured and not guaranteed to be
                # well-formed.
                author_override = None
            else:
                author_override["email"] = f"{username}@{domain_prefix}.{domain}"

        return message, author_override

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

    def _sanitize_lines(
        self,
        lines: Sequence[str],
        *,
        escape_tags: Sequence[str],
        filter_tags: Sequence[str],
    ) -> List[str]:
        """Sanitize lines of a commit message.

        Prepend 'Original-' to lines which begin with escape_tags. Filter
        out lines which begin with filter_tags.
        """
        lowercase_filter_tags = [tag.lower() for tag in filter_tags]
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
            if any((line.startswith(tag, tag_start) for tag in escape_tags)):
                line = prefix_match.group() + "Original-" + line[prefix_match.end() :]
            elif any((tag in lowercase_line for tag in lowercase_filter_tags)):
                continue
            sanitized_lines.append(line)
        return sanitized_lines
