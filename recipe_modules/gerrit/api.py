# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import functools
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from recipe_engine import recipe_api, recipe_test_api, step_data

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.go.chromium.org.luci.common.proto.gerrit import gerrit as gerrit_pb2

if TYPE_CHECKING:
    from . import DEPS

# The return type of api.gerrit.change.change_details().
ChangeDetails = dict[str, Any]


class GerritApi(recipe_api.RecipeApi):
    """Module for querying a Gerrit host through the Gerrit API."""

    m: DEPS

    def host_basename(self, host: str) -> str:
        """https://fuchsia-review.googlesource.com/fuchsia -> fuchsia"""
        return (
            host.rstrip("/")
            .removeprefix("https://")
            .split("/")[0]
            .removesuffix(".googlesource.com")
            .removesuffix("-review")
        )

    def normalize_host(self, host: str) -> str:
        """Remove most elements if present, then add them back."""
        return f"{self.host_basename(host)}-review.googlesource.com"

    def host_from_remote_url(self, remote: str) -> str:
        """Given a git remote URL, returns the Gerrit host."""
        # urlparse doesn't work as expected on scheme-less URLs.
        if "://" not in remote:
            remote = f"https://{remote}"
        parsed_remote = urlparse(self.m.sso.sso_to_https(remote))
        host = parsed_remote.netloc
        host_parts = host.split(".")
        host_parts[0] += "-review"
        return ".".join(host_parts)

    def project_from_remote_url(self, remote: str) -> str:
        """Given a git remote URL, returns the Gerrit project."""
        # urlparse doesn't work as expected on scheme-less URLs.
        if "://" not in remote:
            remote = f"https://{remote}"
        parsed_remote = urlparse(self.m.sso.sso_to_https(remote))
        return parsed_remote.path.strip("/")

    def is_internal_host(self, host: str) -> bool:
        # See go/gob/users/new-host#hiding-projects for details about which hosts are
        # hidden.
        basename = self.host_basename(host)
        if basename.endswith(("-internal", "-private", "-restricted", "-sandbox")):
            return True
        return basename.startswith("googleplex-")

    def resolve_change(self, change: common_pb2.GerritChange) -> tuple[str, str]:
        """Resolve a GerritChange to a URL and ref."""
        url = f"https://{change.host.replace('-review', '')}/{change.project}"
        ref = "refs/changes/%02d/%d/%d" % (
            change.change % 100,
            change.change,
            change.patchset,
        )
        return url, ref

    def parse_change_url(
        self,
        change_url: str,
    ) -> common_pb2.GerritChange | None:
        if match := re.match(
            r"^(https|sso)://"
            r"(?P<host>.*-review\.(?:googlesource|git\.corp\.google)\.com)/"
            r"(?:c/)?"
            r"(?:(?P<project>.*)/\+/)?"
            r"(?P<number>\d+)"
            r"(?:/(?P<patchset>\d+))?$",
            change_url,
        ):
            return common_pb2.GerritChange(
                host=match.group("host"),
                project=match.group("project") or "",
                change=int(match.group("number")),
                patchset=int(match.group("patchset") or 0),
            )
        return None

    def change_link(
        self,
        number: int | str,
        patchset: int | None = None,
        *,
        host: str | None = None,
    ) -> str:
        if not host:
            assert self.host
            host = self.host
        host = self.normalize_host(host)

        patchset_part = ""
        if patchset:
            patchset_part = f"/{patchset}"

        return f"https://{host}/c/{number}{patchset_part}"

    @property
    def _gerrit_path(self) -> recipe_api.Path:
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "infra/tools/luci/gerrit/${platform}",
        )

    @functools.cached_property
    def host(self) -> str | None:
        bb_input = self.m.buildbucket.build.input
        if bb_input.gerrit_changes:
            return bb_input.gerrit_changes[0].host
        elif bb_input.gitiles_commit.host:
            gitiles_host = bb_input.gitiles_commit.host
            return gitiles_host.replace(".", "-review.", 1)
        return None  # pragma: no cover

    def abandon(
        self,
        name: str,
        change_id: str | int,
        message: str | None = None,
        notify: str | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Abandons a change.

        Returns the details of the change, after attempting to abandon.

        Args:
            name (str): The name of the step.
            change_id (str): A change ID that uniquely defines a change on the
                host.
            message (str): A message explaining the reason for abandoning the
                change.
            notify (str): One of "NONE", "OWNER", "OWNER_REVIEWERS", "ALL"
                specifying whom to send notifications to.
            **kwargs: Passed through to _run().
        """
        input_json: dict[str, Any] = {"change_id": str(change_id)}
        if message:
            input_json["input"] = {"message": message}
        if notify:
            assert notify in ("NONE", "OWNER", "OWNER_REVIEWERS", "ALL")
            input_json["input"]["notify"] = notify

        return self._run(
            name=name, subcmd="change-abandon", input_json=input_json, **kwargs
        )

    def create_change(
        self,
        name: str,
        project: str,
        subject: str,
        branch: str,
        topic: str | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Creates a new change for a given project on the gerrit host.

        Returns the details of the newly-created change.

        Args:
            name (str): The name of the step.
            project (str): The name of the project on the host to create a
                change for.
            subject (str): The subject of the new change.
            branch (str): The branch onto which the change will be made.
            topic (str): A gerrit topic that can be used to atomically land the
                change with other changes in the same topic.
            **kwargs: Passed through to _run().
        """
        input_json = {
            "input": {"project": project, "subject": subject, "branch": branch}
        }
        if topic:
            input_json["input"]["topic"] = topic
        return self._run(
            name=name, subcmd="change-create", input_json=input_json, **kwargs
        )

    def set_review(
        self,
        name: str,
        change_id: str | int,
        labels: Mapping[str, int] | None = None,
        message: str | None = None,
        reviewers: Sequence[str] | None = None,
        ccs: Sequence[str] | None = None,
        revision: str = "current",
        notify: str | None = None,
        tag: str | None = None,
        on_behalf_of: str | int | None = None,
        patchset_level_comment: Mapping | None = None,
        robot_comments: Mapping | None = None,
        ignore_automatic_attention_set_rules: bool | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Sets a change at a revision for review. Can optionally set labels, reviewers,
        CCs, and tag.

        Returns updated labels, reviewers, and whether the change is ready for
        review as a JSON dict.

        Args:
            name (str): The name of the step.
            change_id (str): A change ID that uniquely defines a change on the
                host.
            labels (dict): A map of labels (with names as strings, e.g.
              'Code-Review') to the integral values you wish to set them to.
            message (str): A message to be added as a review comment.
            reviewers (list): A list of strings containing reviewer IDs (e.g.
                email addresses).
            ccs (list): A list of strings containing reviewer IDs (e.g. email
                addresses).
            revision (str): A revision ID that identifies a revision for the
                change (default is 'current').
            notify (str): One of "NONE", "OWNER", "OWNER_REVIEWERS", "ALL"
                specifying whom to send notifications to.
            tag (str): A tag to attach to the message, votes and comments.
            on_behalf_of (str): A Gerrit account ID to take the action on behalf
                of, using one of the formats here:
                https://gerrit-review.googlesource.com/Documentation/rest-api-accounts.html#account-id
            patchset_level_comment (dict): A dict in this format
                https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#comment-input
                to add as a comment to the entire patchset.
            robot_comments (dict): Robot comments to send. Should be a mapping
                from file path to list of dicts of this format:
                https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#robot-comment-input
            ignore_automatic_attention_set_rules (bool): Don't automatically add
                anybody to the attention set.
            **kwargs: Passed through to _run().
        """
        input_json: dict[str, Any] = {
            "change_id": str(change_id),
            "revision_id": str(revision),
            "input": {},
        }
        if labels:
            input_json["input"]["labels"] = labels
        if reviewers or ccs:
            input_json["input"]["reviewers"] = []
        if reviewers:
            input_json["input"]["reviewers"] += [{"reviewer": i} for i in reviewers]
        if ccs:
            input_json["input"]["reviewers"] += [
                {"reviewer": i, "state": "CC"} for i in ccs
            ]
        if notify:
            assert notify in ("NONE", "OWNER", "OWNER_REVIEWERS", "ALL")
            input_json["input"]["notify"] = notify
        if on_behalf_of:
            input_json["input"]["on_behalf_of"] = str(on_behalf_of)

        if not tag:
            parts = [
                "autogenerated",
                self.m.buildbucket.build.builder.project,
                self.m.buildbucket.build.builder.builder,
                f"bbid={self.m.buildbucket.build.id}",
            ]
            tag = ":".join(parts)
        input_json["input"]["tag"] = tag

        # TODO(akbiggs): Consider merging the logic that
        # sets "message" and "comments" into just setting
        # "comments", since a patchset-level resolved
        # comment is functionally similar to a message.
        if message:
            input_json["input"]["message"] = message
        if patchset_level_comment:
            input_json["input"]["comments"] = {
                "/PATCHSET_LEVEL": [patchset_level_comment]
            }
        if robot_comments:
            input_json["input"]["robot_comments"] = robot_comments

        if ignore_automatic_attention_set_rules:
            input_json["input"]["ignore_automatic_attention_set_rules"] = (
                ignore_automatic_attention_set_rules
            )

        return self._run(
            name=name, subcmd="set-review", input_json=input_json, **kwargs
        )

    def wip(
        self,
        name: str,
        change_id: str | int,
        message: str | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Marks a change as work-in-progress.

        Args:
            name: The name of the step.
            change_id: A change ID that uniquely defines a change on the host.
            message: A message to be added as a review comment.
            **kwargs: Passed through to _run().
        """
        input_json = {
            "change_id": str(change_id),
            "input": {},
        }
        if message:
            input_json["input"]["message"] = message

        return self._run(name=name, subcmd="wip", input_json=input_json, **kwargs)

    def ready(
        self,
        name: str,
        change_id: str | int,
        message: str | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Marks a change as ready-for-review (or no longer work-in-progress).

        Args:
            name: The name of the step.
            change_id: A change ID that uniquely defines a change on the host.
            message: A message to be added as a review comment.
            **kwargs: Passed through to _run().
        """
        input_json = {
            "change_id": str(change_id),
            "input": {},
        }
        if message:
            input_json["input"]["message"] = message

        return self._run(name=name, subcmd="ready", input_json=input_json, **kwargs)

    def submit(
        self, name: str, change_id: str | int, **kwargs: Any
    ) -> step_data.StepData:
        """Submit a change a repository.

        Returns a JSON dict of details regarding the change.

        Args:
            name (str): The name of the step.
            change_id (str): A change ID that uniquely defines a change on the
                host.
            **kwargs: Passed through to _run().
        """
        return self._run(
            name=name,
            subcmd="submit",
            input_json={"change_id": str(change_id)},
            **kwargs,
        )

    def rebase(
        self,
        name: str,
        change_id: str | int,
        on_behalf_of_uploader: bool = False,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Rebase a change.

        Returns a JSON dict of details regarding the change.

        Args:
            name (str): The name of the step.
            change_id (str): A change ID that uniquely defines a change on the
                host.
            on_behalf_of_uploader (bool): Rebase on behalf of the user that
                uploaded the change instead of as the caller.
            **kwargs: Passed through to _run().
        """
        input_json = {"change_id": str(change_id), "input": {}}
        if on_behalf_of_uploader:
            input_json["input"]["on_behalf_of_uploader"] = True

        return self._run(
            name=name,
            subcmd="rebase",
            input_json=input_json,
            **kwargs,
        )

    def change_details(
        self,
        name: str,
        change_id: str | int,
        query_params: Sequence[str] | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Returns a JSON dict of details regarding a specific change.

        Args:
            name (str): The name of the step.
            change_id (str): A change ID that uniquely defines a change on the
                host.
            query_params (list): A list of Gerrit REST query parameters
                (strings). Documented at
                https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#query-options
            **kwargs: Passed through to _run().
        """
        self._validate_change_query_params(query_params)

        input_json: dict[str, Any] = {"change_id": str(change_id)}
        if query_params:
            input_json["params"] = {"o": query_params}
        return self._run(
            name=name, subcmd="change-detail", input_json=input_json, **kwargs
        )

    def get_commit_message(
        self,
        name: str,
        change_id: str | int,
        test_data: recipe_test_api.StepTestData | None = None,
    ) -> str:
        """Returns the commit message of a change; returns an empty string if a commit message is not found.

        Args:
            name (str): The name of the step.
            change_id (str | int): A change ID that uniquely defines a change on
                the host.
            test_data (recipe_test_api.StepTestData | None): Test data to use
                for the step.
        """
        details = self.change_details(
            name,
            change_id=change_id,
            # Request fields for the current revision and commit message.
            # This is a subset of a list of Gerrit REST query parameters (strings). Documented at
            # https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#query-options
            query_params=["CURRENT_REVISION", "CURRENT_COMMIT"],
            test_data=test_data,
        ).json.output
        return (
            details.get("revisions", {})
            .get(details.get("current_revision"), {})
            .get("commit", {})
            .get("message", "")
        )

    def restore_change(
        self,
        name: str,
        change_id: str | int,
        message: str | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Restores a change.

        Returns the details of the change, after attempting to restore.

        Args:
            name (str): The name of the step.
            change_id (str): A change ID that uniquely defines a change on the
                host.
            message (str): An optional message explaining the reason for restoring
                the change.
            **kwargs: Passed through to _run().
        """
        input_json: dict[str, Any] = {"change_id": str(change_id)}
        if message:
            input_json["input"] = {"message": message}
        return self._run(name=name, subcmd="restore", input_json=input_json, **kwargs)

    def change_query(
        self,
        name: str,
        query_string: str,
        query_params: Sequence[str] | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Searches for changes.

        Returns a list of matched changes (or None if no changes were matched).
        See the Gerrit documentation for supported query params:

        Args:
            name (str): The name of the step.
            query_string (str): The parameters to use for the search, e.g.
                'status:open+-status:wip. See the Gerrit docs for supported
                parameters:
                https://gerrit-review.googlesource.com/Documentation/user-search.html#_search_operators
            query_params (list): A list of Gerrit REST query parameters
                (strings). Documented at
                https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#query-options
            **kwargs: Passed through to _run().

        Returns:
          A `step_data.StepData` with the search results in its `json.output`.
        """
        self._validate_change_query_params(query_params)

        input_json: dict[str, Any] = {"params": {"q": query_string}}
        if query_params:
            input_json["params"]["o"] = query_params
        return self._run(
            name=name, subcmd="change-query", input_json=input_json, **kwargs
        )

    def get_mergeable(
        self,
        name: str,
        change_id: str | int,
        revision_id: str = "current",
        **kwargs: Any,
    ) -> step_data.StepData:
        """Query whether a change is submittable.

        Returns a JSON dict of details regarding the change.

        Args:
            name (str): The name of the step.
            change_id (str): A change ID that uniquely defines a change on the
                host.
            revision_id (str): An ID that uniquely identifies the patchset in
                the change.
            **kwargs: Passed through to _run().
        """
        return self._run(
            name=name,
            subcmd="get-mergeable",
            input_json={"change_id": str(change_id), "revision_id": revision_id},
            **kwargs,
        )

    def unsubmitted_changes_in_stack(
        self,
        name: str,
        change_id: str | int,
        query_params: Sequence[str] | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Returns a JSON dict of unsubmitted parent changes.

        See https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#submitted-together

        Args:
            name (str): The name of the step.
            change_id (str): A change ID that uniquely defines a change on the
                host.
            query_params (list): A list of Gerrit REST query parameters (strings).
                Documented at
                https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#query-options
            **kwargs: Passed through to _run().
        """
        self._validate_change_query_params(
            query_params, extra_allowed=["NON_VISIBLE_CHANGES", "TOPIC_CLOSURE"]
        )

        input_json: dict[str, Any] = {"change_id": str(change_id)}
        if query_params:
            input_json["params"] = {"o": query_params}
        return self._run(
            name=name,
            subcmd="changes-submitted-together",
            input_json=input_json,
            **kwargs,
        )

    def list_robot_comments(
        self, name: str, change_id: str | int, revision_id: str = "", **kwargs: Any
    ) -> step_data.StepData:
        """List comments on a change.

        Returns a list of comments on the given change.
        See the Gerrit documentation for supported query params:

        Args:
            name (str): The name of the step.
            change_id (str): A change ID that uniquely defines a change on the
                host.
            revision_id (str): An ID that uniquely identifies the patchset in the
            change. If omitted, comments from all patchsets will be returned.
            **kwargs: Passed through to _run().

        Returns:
          A `step_data.StepData` with the results in its `json.output`.
        """
        input_json = {
            "change_id": str(change_id),
            "revision_id": str(revision_id),
        }
        return self._run(
            name=name, subcmd="list-robot-comments", input_json=input_json, **kwargs
        )

    def list_change_comments(
        self, name: str, change_id: str | int, **kwargs: Any
    ) -> step_data.StepData:
        """List comments on a change.

        Returns a list of comments on the given change.
        See the Gerrit documentation for supported query params:

        Args:
            name (str): The name of the step.
            change_id (str): A change ID that uniquely defines a change on the
                host.
            **kwargs: Passed through to _run().

        Returns:
          A `step_data.StepData` with the results in its `json.output`.
        """
        input_json = {"change_id": str(change_id)}
        return self._run(
            name=name, subcmd="list-change-comments", input_json=input_json, **kwargs
        )

    def create_branch(
        self, name: str, project: str, ref: str, revision: str, **kwargs: Any
    ) -> step_data.StepData:
        """Create a branch.

        Args:
            name (str): The name of the step.
            project (str): The name of the project.
            ref (str): The name of the branch to create.
            revision (str): The revision that the branch should point to.
        """
        input_json = {
            "project_id": project,
            "input": {"ref": ref, "revision": revision},
        }
        return self._run(
            name=name, subcmd="create-branch", input_json=input_json, **kwargs
        )

    def account_query(
        self,
        name: str,
        query_string: str,
        query_params: Sequence[str] | None = None,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Search for accounts.

        Returns a list of matching accounts.
        See the Gerrit documentation for supported query params:

        Args:
            name (str): The name of the step.
            query_string (str): The parameters to use for the search, e.g.
                'email:nobody@example.com'. See the Gerrit docs for supported
                parameters:
                https://gerrit-review.googlesource.com/Documentation/user-search-accounts.html
            query_params (list): A list of Gerrit REST query parameters
                (strings). Documented at
                https://gerrit-review.googlesource.com/Documentation/rest-api-accounts.html
            **kwargs: Passed through to _run().

        Returns:
          A `step_data.StepData` with the results in its `json.output`.
        """
        input_json: dict[str, Any] = {"params": {"q": query_string}}
        if query_params:
            input_json["params"]["o"] = query_params
        return self._run(
            name=name, subcmd="account-query", input_json=input_json, **kwargs
        )

    def ensure_patchset_comment(
        self,
        step_name: str,
        change: ChangeDetails,
        host: str,
        message: str,
        tag: str,
        dry_run: bool,
    ) -> None:
        """Ensures that the latest patchset has the given comment.

        Skips adding a comment if a comment with the given tag already exists on
        the latest patchset.
        """
        if dry_run:
            step = self.m.step.empty(step_name)
            step.presentation.step_summary_text = "dry run, sending comments"
            step.presentation.logs["comment"] = message
        elif not self.latest_patchset_has_message_tag(change, tag):
            self.set_review(
                step_name,
                change_id=self.m.url.unquote(change["id"]),
                host=host,
                message=message,
                notify="OWNER",
                tag=tag,
            )

    def latest_patchset_has_message_tag(self, change: ChangeDetails, tag: str) -> bool:
        """Checks if a message with the given tag exists for the latest patchset."""
        current_revision_number = change["current_revision_number"]
        for message in change["messages"]:
            # We check if any message on the current patchset has this tag
            if (
                message["_revision_number"] == current_revision_number
                and message.get("tag") == tag
            ):
                return True
        return False

    def _run(
        self,
        name: str,
        subcmd: str,
        input_json: dict,
        host: str | None = None,
        test_data: recipe_test_api.StepTestData | None = None,
        max_attempts: int = 1,
        infra_step: bool = True,
        **kwargs: Any,
    ) -> step_data.StepData:
        """Invoke the gerrit command-line interface.

        Args:
            name (str): The name of the step.
            subcmd (str): The subcommand to invoke.
            input_json (json): Input to the subcommand.
            host (str): The Gerrit host to make the query against.
                If not set, inferred from Buildbucket input.
            test_data (recipe_test_api.StepTestData): Test JSON output data for
                this step.
            max_attempts (int): The maximum number of times to attempt this
                command.
            infra_step (bool): Whether this should be considered an infra step.
            **kwargs (dict): Passed through to api.step().
        """
        if not host:
            assert self.host
            host = self.host
        host = self.normalize_host(host)

        cmd = [
            self._gerrit_path,
            subcmd,
            "-host",
            "https://" + host,
            "-input",
            self.m.json.input(input_json),
            "-output",
            self.m.json.output(),
        ]

        # If there's test data, create a factory for it.
        step_test_data = None
        if test_data is not None:
            step_test_data = lambda: test_data

        kwargs.setdefault("timeout", 10 * 60)

        assert max_attempts >= 1
        sleep = 5
        attempt = 0
        while True:
            try:
                # Run the gerrit client command.
                return self.m.step(
                    name,
                    cmd,
                    step_test_data=step_test_data,
                    infra_step=infra_step,
                    **kwargs,
                )
            except self.m.step.StepFailure:
                # Raise exception if not a transient failure or on the last attempt
                step = self.m.step.active_result
                # Most gerrit command failures result in an exit code of 1, but
                # timeouts have an exit code of -15 because the recipe engine
                # kills them with SIGTERM which is 15.
                if step.retcode not in (1, -15) or attempt >= max_attempts - 1:
                    raise
                self.m.time.sleep(sleep)
                sleep *= 2
                attempt += 1
            finally:
                try:
                    step = self.m.step.active_result
                except ValueError:  # pragma: no cover
                    # Trying to access `api.step.active_result` may raise a
                    # ValueError if the expected step did not get run, e.g.
                    # because another exception occurred first.
                    pass
                else:
                    step.presentation.logs["json.input"] = self.m.json.dumps(
                        input_json, indent=2
                    ).splitlines()

                    # If this call operates on a single change id, link to it.
                    if change_id := input_json.get("change_id"):
                        # Gerrit /q/ URLs don't work with the "project~num" ID
                        # format returned by the API, so extract just the change
                        # number.
                        if m := re.match(r"^(?P<repo>[^~]+)~(?P<num>\d+)$", change_id):
                            project, change_num = m.group("repo"), m.group("num")
                            url = f"https://{host}/c/{project}/+/{change_num}"
                        else:
                            url = f"https://{host}/q/{change_id}"

                        step.presentation.links["gerrit link"] = url

    def _validate_change_query_params(
        self,
        query_params: Sequence[str] | None,
        extra_allowed: Sequence[str] = (),
    ) -> None:
        """Check that the change query params are valid.

        Valid params are listed here:
        https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#query-options

        Args:
            query_params: The parameters to validate.
            extra_allowed: Additional allowed query parameters for a specific
            endpoint.
        """
        if not query_params:
            return
        bad = [
            q
            for q in query_params
            if not hasattr(gerrit_pb2.QueryOption, q) and q not in extra_allowed
        ]
        assert not bad, f"Invalid Gerrit query param(s): {', '.join(bad)}"
