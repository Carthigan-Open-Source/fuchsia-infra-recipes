# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import dataclasses
import datetime
import re
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlparse

from recipe_engine import config_types, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia.git import api as git_api
from RECIPE_MODULES.fuchsia.roll_commit_message import api as roll_commit_message_api
from RECIPE_MODULES.fuchsia.utils import pluralize

if TYPE_CHECKING:
    from . import DEPS

# A newline is required between the divider and the real footers. Otherwise the
# divider will be in the last paragraph of the commit message, which will break
# Gerrit commit-msg hooks that check for an existing Change-Id footer, and don't
# consider footers in the last paragraph if it contains any non-footer lines.
COMMIT_MESSAGE = """{prefix} {header}
{body}
{divider}

{comment_footers}"""

COMMIT_HEADER = """{project} {old}..{new} ({commits})"""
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
    # Gitwatcher comments on bugs referenced with any of these keywords, so
    # rolls that copy them verbatim would cause duplicate bug comments. Keep in
    # sync with google3/chrome/ops/workflow/boq/gitwatcher/utils/commit_parser.go.
    re.compile(
        r"(bugs?|bugfix|issues?|google-bug-id|cts-coverage-bug|reference-bug-id"
        r"|fix|fixes|fixing|fixed)\s*[:=#]",
        re.IGNORECASE,
    ),
    "Reviewed-on:",
]

# If we're embedding the original commit message, remove lines which contain
# these tags.
FILTER_TAGS = [
    "API-Review:",
    "Acked-by:",
    "Auto-Submit:",
    re.compile(r"\S*-Auto-Submit:"),
    "Build-Only:",
    "CC:",
    "Change-Id:",
    "Commit:",
    "Commit-Queue:",
    "Conv:",
    "Copybara-Verified:",
    "Cq-Cl-Tag:",
    "Cq-Depend:",
    "CQ-Do-Not-Cancel-Tryjobs:",
    "Cq-Include-Trybots:",
    "Cr-Commit-Position:",
    "Docs-Not-Needed:",
    "Lint:",
    "No-Equivalent-Builders:",
    "No-Presubmit:",
    "No-Test-Exoneration:",
    "No-Tree-Checks: true",
    "No-Try: true",
    "Override-Tryjobs-For-Automation:",
    "Presubmit-Verified:",
    "Reviewed-by:",
    "Rolled-Commits:",
    "Rolled-Repo:",
    "Roller-URL:",
    "Signed-off-by:",
    "Tag:",
    "Testability-Review:",
    "Tested-by:",
    "Tests-Not-Needed:",
    "Want-Code-Review:",
    "Want-Review:",
]


@dataclasses.dataclass
class Commit:
    _api: DEPS
    hash: str
    message: str
    gerrit_host: str | None = None
    project: str | None = None
    number: int | None = None
    author: git_api.Author | None = None

    @property
    def gerrit_url(self) -> str | None:
        if not self.gerrit_host or not self.number:
            return None
        project_part = f"/c{self.project}/+/" if self.project else ""
        return f"https://{self.gerrit_host}{project_part}{self.number}"

    @property
    def gitiles_url(self) -> str | None:
        if not self.gerrit_host or not self.project:
            return None  # pragma: no cover
        gerrit_name = self._api.gerrit.host_basename(self.gerrit_host)
        project = self.project.lstrip("/")
        return f"https://{gerrit_name}.googlesource.com/{project}/+/{self.hash}"

    @property
    def label(self) -> str:
        """Short version of the hash, maybe with a URL."""
        if url := self.gerrit_url:
            return f"{self.hash[:7]}:{url}"
        if url := self.gitiles_url:
            return f"{self.hash[:7]}:{url}"
        return self.hash[:7]  # pragma: no cover

    @property
    def first_line(self) -> str:
        return self.message.splitlines()[0]

    def oneline(self) -> str:
        return f"{self.label} {self.first_line}"


def _match_tag(
    line: str,
    tag: re.Pattern | str,
    i: int | None = None,
) -> bool:
    if isinstance(tag, re.Pattern):
        return bool(tag.match(line[i:]))
    return line.lower().startswith(tag.lower(), i)


def _sanitize_lines(
    lines: Sequence[str],
    *,
    escape_tags: Sequence[str | re.Pattern],
    filter_tags: Sequence[str | re.Pattern],
) -> list[str]:
    """Sanitize lines of a commit message.

    Prepend 'Original-' to lines which begin with escape_tags. Filter
    out lines which begin with filter_tags.
    """
    sanitized_lines = []
    for line in lines:
        # Rolls and relands contain the original commit message with each line
        # prefixed with "> " (likewise, a reland of a reland will contain
        # double-prefixed lines). Bugdroid disregards the prefix when finding
        # bugs to comment on, so to prevent it from adding comments for rolls
        # of revert/reland CLs, we should also escape >-prefixed tags.
        prefix_match = re.match(r"(> )*", line)
        assert prefix_match is not None
        tag_start = prefix_match.end()
        if any(_match_tag(line, tag, tag_start) for tag in escape_tags):
            line = prefix_match.group() + "Original-" + line[prefix_match.end() :]
        elif any(_match_tag(line, tag) for tag in filter_tags):
            continue
        sanitized_lines.append(line)
    return sanitized_lines


@dataclasses.dataclass
class Roll(roll_commit_message_api.BaseRoll):
    """Representation of an update to a submodule or other Git sub-project."""

    repo_url: str
    repo_short_name: str
    old_revision: str
    new_revision: str
    # Commits are listed in descending order (newest first).
    commits: list[Commit] = dataclasses.field(default_factory=list)

    def short_name(self) -> str:
        return self.repo_short_name

    def message_header(self, force_summary_version: bool = False) -> str:
        assert self.commits
        if len(self.commits) > 1 or force_summary_version:
            return COMMIT_HEADER.format(
                project=self.repo_short_name,
                old=self.old_revision[:7],
                new=self.new_revision[:7],
                commits=pluralize("commit", len(self.commits)),
            )

        return SINGLE_COMMIT_HEADER.format(
            project=self.repo_short_name,
            original_header=self.commits[0].message.splitlines()[0],
        )

    def message_body(
        self,
        *,
        force_summary_version: bool = False,
        escape_tags: Sequence[str | re.Pattern] | None = None,
        filter_tags: Sequence[str | re.Pattern] | None = None,
    ) -> str:
        # To disable these arguments set them to an empty sequence, not None.
        if escape_tags is None:
            escape_tags = tuple(ESCAPE_TAGS)
        if filter_tags is None:
            filter_tags = tuple(FILTER_TAGS)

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

    def output_property(self) -> dict[str, str]:
        return GitRepoRollerApi.output_property(
            remote=self.repo_url,
            repo_short_name=self.short_name(),
            old_rev=self.old_revision,
            new_rev=self.new_revision,
        )


class BackwardsRollError(recipe_api.InfraFailure):
    pass


class GitRepoRollerApi(recipe_api.RecipeApi):
    """GitRepoRollerApi provides logic for roller recipes."""

    m: DEPS

    BackwardsRollError = BackwardsRollError
    Roll = Roll
    Commit = Commit

    def get_roll(
        self,
        repo_url: str,
        repo_short_name: str,
        old_rev: str,
        new_rev: str,
        gerrit_host: str | None = None,
        log_limit: int = 500,
    ) -> Roll:
        log = self.m.utils.retry(
            lambda: self.m.gitiles.log(
                repo_url,
                f"{old_rev}..{new_rev}",
                step_name=f"log {repo_short_name}",
                limit=log_limit,
            ),
            max_attempts=5,
            sleep=30,
        )
        if not log:
            self.raise_backwards_roll_error(old_rev, new_rev)

        return self.get_roll_from_log(repo_url, repo_short_name, log, gerrit_host)

    def raise_backwards_roll_error(self, old_rev: str, new_rev: str) -> None:
        reason = (
            f"Detected backwards roll: expected {old_rev[:7]} to precede "
            f"{new_rev[:7]} in git history"
        )
        self.m.step.empty("detected backwards roll", step_text=reason)
        raise BackwardsRollError(reason)

    def get_roll_from_log(
        self,
        repo_url: str,
        repo_short_name: str,
        log: list[dict[str, Any]],
        gerrit_host: str | None = None,
    ) -> Roll:
        assert log, f"empty log for {repo_url}"
        if not gerrit_host:
            gerrit_host = self.m.gerrit.normalize_host(urlparse(repo_url).netloc)

        commit_lines = []

        with self.m.step.nest(f"get gerrit change numbers for {repo_short_name}"):
            roll = Roll(
                repo_url=repo_url,
                repo_short_name=repo_short_name,
                old_revision=log[-1]["parents"][0],
                new_revision=log[0]["id"],
            )

            old_pres = self.m.step.empty("old revision").presentation
            old_pres.step_summary_text = roll.old_revision

            new_pres = self.m.step.empty("new revision").presentation
            new_pres.step_summary_text = roll.new_revision

            self.m.step.empty(pluralize("commit", len(log)))

            found_change_number = False
            failures = 0
            for i, commit in enumerate(log):
                cmt = Commit(
                    _api=self.m,
                    hash=commit["id"],
                    message=commit["message"],
                    author=commit["author"],
                    project=urlparse(repo_url).path,
                    gerrit_host=gerrit_host,
                )
                roll.commits.append(cmt)

                if not gerrit_host:
                    pass  # pragma: no cover

                # If there are more than 100 commits to be rolled then link to gitiles
                # instead of to gerrit so we don't need to look up change numbers. Also do
                # this if there have been more than five failures to retrieve metadata
                # about Gerrit changes. (The gitiles link is the fallback so there's no
                # need for gitiles-specific code here.)
                elif len(log) < 100 and failures < 5:
                    # Stop attempting to get a change number if we've seen 10 commits
                    # and none of them had change numbers. In that case, we're probably
                    # rolling a repository that doesn't use Gerrit.
                    if i < 10 or found_change_number:
                        try:
                            step = self.m.gerrit.change_details(
                                f"change details for {cmt.label}",
                                commit["id"],
                                host=gerrit_host,
                                test_data=cast(
                                    recipe_test_api.RecipeTestApi, self.m.json.test_api
                                ).output({"_number": 12345}),
                                ok_ret=(0, 1),
                                max_attempts=2,
                                timeout=datetime.timedelta(seconds=20),
                            )
                            if step.retcode == 0:
                                change = step.json.output
                                cmt.project = urlparse(repo_url).path
                                cmt.number = change["_number"]
                                found_change_number = True

                        except self.m.step.StepFailure:  # pragma: no cover
                            failures += 1

                commit_lines.append(cmt.oneline())

        return roll

    def get_author_override(
        self,
        *rolls: roll_commit_message_api.BaseRoll,
        domain_prefix: str | None = None,
    ) -> git_api.Author | None:
        # If all the commits being rolled are by a single author, use that author's
        # name for the roll change, except with domain_prefix prepended onto the
        # email domain, so we don't truly attribute the change to the author.

        # Non-standard way of checking if things match because Author objects
        # are not hashable.

        # Set domain_prefix to the empty string to disable.
        if domain_prefix is None:
            project = self.m.buildbucket.build.builder.project
            project = project.removesuffix("-internal")
            project = project.replace("turquoise", "fuchsia")
            domain_prefix = f"{project}.infra.roller"

        unique_authors = {
            # Extract just the name and email fields because "author" fields may
            # also include timestamps, which we don't care about for checking
            # author equality.
            (commit.author["name"], commit.author["email"])
            for roll in rolls
            for commit in getattr(roll, "commits", ())
            if commit.author
        }

        if len(unique_authors) != 1:
            return None

        name, email = unique_authors.pop()

        # If the original author was a service account (e.g., we are rolling a roll)
        # just use the current roller service account as the author instead of the
        # original. There's little benefit to attributing the roll to the original
        # service account author, and it's clearer what's happening in the
        # downstream project if we just use the current task service account.
        if email.endswith(".gserviceaccount.com"):
            return None

        try:
            username, domain = email.split("@")
        except ValueError:
            # Don't override the author if the committer email is invalid.
            # The commit email is user-configured and not guaranteed to be
            # well-formed.
            return None
        if domain_prefix:
            domain_prefix = f"{domain_prefix.rstrip('.')}."
        return {
            "name": name,
            "email": f"{username}@{domain_prefix or ''}{domain}",
        }

    def resolve_new_revision(
        self,
        repo: str,
        default_ref: str,
        remotes_equivalent: Callable[[str, str], bool | None] | None = None,
        old_rev: str | None = None,
        min_baking_delay_days: int = 0,
        readonly: bool | None = None,
        allow_gerrit_changes: bool = False,
    ) -> str:
        """Resolve the revision to roll to.

        If a triggering `gitiles_commit` (or, when `allow_gerrit_changes=True`,
        a triggering `gerrit_changes` entry) matches the repository, resolve
        and use that revision. Otherwise, fall back to rolling to `default_ref`
        (often the main branch), subject to `min_baking_delay_days` if
        `old_rev` is provided.

        Emergency Override:
        When an explicit `gitiles_commit` (or matching `gerrit_changes` CL when
        `allow_gerrit_changes=True`) is provided in the Buildbucket input (e.g.,
        via a human-triggered led job targeting a specific revision or a roller
        tryjob), we return that commit immediately, bypassing any
        `min_baking_delay_days` checks.
        """

        if not remotes_equivalent:
            remotes_equivalent = lambda x, y: x == y

        if allow_gerrit_changes:
            # Check triggering Gerrit CLs before `input.gitiles_commit` because
            # `recipe_wrapper` populates `gitiles_commit` with the CL's base
            # branch HEAD on presubmits. Only resolve Gerrit changes belonging
            # to `repo`; tryjobs can also be triggered by CLs in other repos
            # (e.g. config/recipe presubmits on `integration` or
            # `infra/recipes`), in which case we fall through.
            for gerrit_change in self.m.buildbucket.build.input.gerrit_changes:
                change_remote, change_ref = self.m.gerrit.resolve_change(gerrit_change)
                if remotes_equivalent(change_remote, repo):
                    return self.m.git.get_remote_ref(
                        repo,
                        change_ref,
                        step_name=(
                            f"resolve CL {gerrit_change.change}/{gerrit_change.patchset}"
                        ),
                    )

        input_commit = self.m.buildbucket.build.input.gitiles_commit
        gitiles_remote = f"https://{input_commit.host}/{input_commit.project}"
        # Emergency Override / Explicit Revision: If a human operator or automated tool
        # triggered this build with a specific input commit, return it immediately
        # without evaluating baking delay timestamps.
        if input_commit.id and remotes_equivalent(gitiles_remote, repo):
            return input_commit.id  # pragma nocover
        assert default_ref, (
            "`default_ref` property is required when there's no input commit"
        )
        head_rev = self.m.git.get_remote_branch_head(repo, default_ref)
        if not min_baking_delay_days or not old_rev or head_rev == old_rev:
            return head_rev

        baked_commit = self.m.baking_delay.get_newest_baked_commit(
            repo_url=repo,
            old_rev=old_rev,
            head_rev=head_rev,
            min_baking_delay_days=min_baking_delay_days,
            readonly=readonly,
            ref=default_ref,
        )
        if not baked_commit:
            self.m.step.empty(
                f"waiting for commits to bake in {repo}",
                step_text=(
                    f"min_baking_delay_days={min_baking_delay_days}"
                    "<br>To override for urgent CVEs: re-run builder with property"
                    " min_baking_delay_days=0 or specify an explicit input commit."
                ),
            )
            return old_rev
        return baked_commit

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

    @staticmethod
    def output_property(
        remote: str, repo_short_name: str, old_rev: str, new_rev: str
    ) -> dict[str, Any]:
        return {
            "remote": remote,
            "name": repo_short_name,
            "old": old_rev,
            "new": new_rev,
        }

    def update_readme_fuchsia(
        self,
        readme_path: config_types.Path,
        *,
        fetch_cwd: config_types.Path,
        roll: Roll,
    ) -> None:
        """Update `Revision:` in `readme_path` if the rolled commit exists upstream.

        Does nothing unless `readme_path` exists and contains both `URL:` and
        `Revision:` fields. Resolves the candidate revision from the first
        commit's `GitOrigin-RevId` footer if present, falling back to
        `roll.new_revision`, and checks whether it exists on `URL:` by running a
        shallow `git fetch` in `fetch_cwd`.

        If the fetch succeeds and `Revision:` changes, rewrites `readme_path`
        and stages it with `git add` in the caller's current `context` cwd (not
        `fetch_cwd`). The caller's cwd must be inside the git repository
        containing `readme_path`.

        Args:
            readme_path: Path to the `README.fuchsia` file to update.
            fetch_cwd: Path to an existing git repository directory used to run
                the shallow `git fetch` existence check.
            roll: The roll whose new revision (or `GitOrigin-RevId` footer)
                should be recorded.
        """
        if not self.m.path.exists(readme_path):
            return
        content = self.m.file.read_text("read README.fuchsia", readme_path)
        url_exists = re.search(
            r"^URL:\s*([^\s\n]+)",
            content,
            re.MULTILINE | re.IGNORECASE,
        )
        revision_exists = re.search(
            r"^Revision:\s*([^\s\n]+)",
            content,
            re.MULTILINE | re.IGNORECASE,
        )
        if url_exists and revision_exists:
            roll_revision = roll.new_revision
            if roll.commits:
                footer = self.m.git.read_commit_footer(
                    roll.commits[0].message, "GitOrigin-RevId"
                )
                if footer:
                    roll_revision = footer
            with self.m.context(cwd=fetch_cwd):
                fetch_step = self.m.git.fetch(
                    url_exists.group(1),
                    refspec=roll_revision,
                    depth=1,
                    filters="tree:0",
                    recurse_submodules=False,
                    ok_ret="any",
                )
            if fetch_step.retcode == 0:
                # If the new roll's revision is a commit hash on
                # the upstream, replace the README.fuchsia's
                # Revision with this commit. This protects the
                # Revision field from being updated to a commit
                # hash that only exists on the forked repo.
                new_content = re.sub(
                    r"^(Revision:\s*)[^\s\n]+",
                    r"\g<1>" + roll_revision,
                    content,
                    flags=re.MULTILINE | re.IGNORECASE,
                )
                if content != new_content:
                    self.m.file.write_text(
                        "update README.fuchsia",
                        readme_path,
                        new_content,
                    )
                    self.m.git.add(
                        "stage README.fuchsia",
                        pathspec=str(readme_path),
                    )
