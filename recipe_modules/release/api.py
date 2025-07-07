# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import re

import attr

from recipe_engine import recipe_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2

# Regex patterns for each part of a release version.
MAJOR_PATTERN = r"[0-9]{1,10}"
DATE_PATTERN = r"[0-9]{8}"
RELEASE_PATTERN = r"[0-9]{1,10}"
CANDIDATE_PATTERN = r"[1-9][0-9]{0,9}"


def int_match(pattern):
    """Constructs an attrs validator asserting that an int matches the pattern.

    Conforms to the attrs validator API, raising an exception if the
    given value does not match the validator's pattern.
    """
    regex = re.compile(r"^%s$" % pattern)

    def validator(_, attribute, value):
        match = regex.match(str(value))
        assert match, (
            f"{attribute.name!r} value {value!r} does not match regex {pattern!r}"
        )

    return validator


@attr.s(eq=True, order=True)  # Set up __eq__() and __lt__() based on attribs.
class ReleaseVersion:
    """Representation of a release version, versioned by major number > date > release
    number > candidate number.

    ReleaseVersions are guaranteed to be valid release versions. An
    AssertionError will be raised if an invalid release version would be
    created upon initialization or modification.
    """

    # Note that the order of the attrib declarations is also the order in which
    # they are compared when doing less-than/greater-than comparisons. So it's
    # important that they be defined in order of "significance", most significant
    # first.
    major = attr.ib(converter=int, validator=int_match(MAJOR_PATTERN))
    date = attr.ib(converter=int, validator=int_match(DATE_PATTERN))
    release = attr.ib(converter=int, validator=int_match(RELEASE_PATTERN))
    candidate = attr.ib(converter=int, validator=int_match(CANDIDATE_PATTERN))

    _TEMPLATE = "{major}.{date}.{release}.{candidate}"

    def __str__(self):
        """Returns the release version as a string, e.g. "8.20220503.1.1"."""
        return self._TEMPLATE.format(
            major=self.major,
            date=self.date,
            release=self.release,
            candidate=self.candidate,
        )

    @classmethod
    def get_regexp(
        cls,
        major=MAJOR_PATTERN,
        date=DATE_PATTERN,
        release=RELEASE_PATTERN,
        candidate=CANDIDATE_PATTERN,
    ):
        """Create a regexp that matches release version strings.

        Default values can be overridden to restrict regexp matching.
        """
        # pylint: disable=anomalous-backslash-in-string
        return cls._TEMPLATE.replace(".", r"\.").format(
            major=f"(?P<major>{major})",
            date=f"(?P<date>{date})",
            release=f"(?P<release>{release})",
            candidate=f"(?P<candidate>{candidate})",
        )

    @classmethod
    def from_string(cls, string):
        """Create a release version from a string."""
        match = re.search(cls.get_regexp(), string)
        assert match, f"{string} is not a valid release version"
        return cls(
            major=match.group("major"),
            date=match.group("date"),
            release=match.group("release"),
            candidate=match.group("candidate"),
        )

    @property
    def tag_name(self):
        """Returns the git tag for this version, e.g. "releases/8.20220503.1.1"."""
        return "releases/" + str(self)


class ReleaseApi(recipe_api.RecipeApi):
    """The release module provides utilities for release commit and version
    generation on a git repository."""

    ReleaseVersion = ReleaseVersion

    _REVISION_LENGTH = 10
    _BUILDSET_TEMPLATE = "commit/gitiles/{stripped_https_remote}/+/{revision}"

    def format_commit_message(self, msg, footers=(), include_build_url=True):
        """Construct a commit message of the form used for release operations.

        Args:
            msg (str): Content of the commit message.
            footers (seq of str): Footers to add.
            include_build_url (bool): Whether to add a footer with a link to the
                build that generated the commit.

        Returns:
            str: Full commit message.
        """
        lines = [
            f"[release] {msg.rstrip()}",
            "",
        ]
        lines.extend(footers)
        if include_build_url:
            lines.append(f"Release-Operation-Build: {self.m.buildbucket.build_url()}")
        return "\n".join(lines)

    def get_major_number(self, repo_path):
        """Get the major number from the root of the input repository in the
        file named MILESTONE.

        Args:
          repo_path (Path): Local git repository to get major number from.

        Returns:
          int: Major number.
        """
        contents = self.m.file.read_text(
            "get major number",
            repo_path / "MILESTONE",
            test_data="0\n",
        )
        return int(contents.strip("\n"))

    def write_major_number(self, number, repo_path):
        """Write the major number in the root of the input repository in the
        file named MILESTONE.

        Args:
          repo_path (Path): Local git repository containing MILESTONE file at
            the root.
        """
        self.m.file.write_text(
            "write major number", repo_path / "MILESTONE", f"{int(number)}\n"
        )

    def get_current_release_version(self, repo_path):
        """Returns the release version corresponding to the current build's input commit.

        Throws if there is no corresponding release version.
        """
        revision = str(self.m.buildbucket.build.input.gitiles_commit.id)
        return self.ref_to_release_version(revision, repo_path)

    def get_previous_release_version(self, release, repo_path):
        """Gets the most recent release version up to a given release.

        Args:
          release (ReleaseVersion): The release version to search up to.
          repo_path (Path): The git repository containing the release branches.

        Returns:
          Optional[ReleaseVersion]: The release version right before release,
            if one exists.
        """
        result = None
        release_tags = self.get_branches(repo_path, remotes=True)
        for release_tag in release_tags:
            past_release = ReleaseVersion.from_string(
                release_tag.replace("releases/", "")
            )
            if past_release >= release:
                continue
            if result is None or past_release > result:
                result = past_release
        return result

    def get_initial_release_version(
        self,
        candidate_version_increment,
        release_version_initialization,
        date,
        repo_path,
    ):
        """Get an initial release version.

        An initial release version depends on the input date and major number
        found at the root of the repository.

        Args:
          repo_path (Path): Local git repository to get major number from.
          date (str): Release date as YYYYMMDD.
          candidate_version_increment (int): Initial value and incrementation of the candidate number.
          release_version_initialization (int): Initial value of the release number.

        Returns:
          ReleaseVersion: Initial release version.
        """
        if not candidate_version_increment:
            candidate_version_increment = 1

        return ReleaseVersion(
            major=self.get_major_number(repo_path),
            date=date,
            release=release_version_initialization,
            candidate=candidate_version_increment,
        )

    def get_next_release_version(
        self,
        ref,
        date,
        candidate_version_increment,
        release_version_initialization,
        repo_path,
    ):
        """Get next release version for a ref and date.

        If there is a release version reachable on ref for the input date, the
        next release version is the max existing release version reachable on ref
        with its release number incremented by 1, and candidate number reset to candidate_version_increment.
        If no candidate_version_increment is set, default to 1.
        Otherwise, the next release version is an initial release version for
        the input date.

        Args:
          ref (str): Target git ref.
          date (str): Release date as YYYYMMDD.
          repo_path (Path): Local git repository to query release versions.
          candidate_version_increment (int): Initial value and incrementation of the candidate number.
          release_version_initialization (int): Initial value of the release number.

        Returns:
          ReleaseVersion: Next release version.
        """
        release_versions = self.get_release_versions(
            ref=ref, date=date, repo_path=repo_path
        )
        release_version = self.get_initial_release_version(
            date=date,
            candidate_version_increment=candidate_version_increment,
            release_version_initialization=release_version_initialization,
            repo_path=repo_path,
        )
        if release_versions:
            latest_release_version = max(release_versions)
            # If the latest release version on branch matches input date, increment
            # release number by 1.
            if latest_release_version.date == int(date):
                release_version = attr.evolve(
                    release_version,
                    release=latest_release_version.release + 1,
                )
        return release_version

    def get_next_candidate_version(
        self, ref, repo_path, candidate_version_increment, add_track=False
    ):
        """Get next candidate version for a ref.

        The next candidate version is ref's release version with its candidate
        version incremented by candidate_version_increment.
        If no candidate_version_increment define default to 1.

        Args:
          ref (str): Target git ref.
          repo_path (Path): Local git repository to resolve release version.
          add_track (bool): Whether to start a new track.
          candidate_version_increment (int): Initial value and incrementation of the candidate number.

        Returns:
          ReleaseVersion: Next candidate version.

        Raises:
          StepFailure: input ref is not a git tag, or it is a tag but not a
            valid release version.
        """

        if not candidate_version_increment:
            candidate_version_increment = 1

        release_version = self.ref_to_release_version(ref=ref, repo_path=repo_path)
        if not release_version:
            return None
        if add_track:
            next_candidate = int(str(release_version.candidate) + "001")
        else:
            # For example, if the current candidate is 5 and candidate_version_increment
            # is 100, the next candidate should be 100 rather than 105.
            # Similarly, if candidate_version_increment is 1 the next candidate should be 6.
            next_candidate = (
                release_version.candidate
                - (release_version.candidate % candidate_version_increment)
                + candidate_version_increment
            )
        return attr.evolve(release_version, candidate=next_candidate)

    def get_release_versions(self, ref, repo_path, date=DATE_PATTERN):
        """Get release versions for a ref and date.

        Args:
          ref (str): Target git ref.
          date (str): Release date as YYYYMMDD. Accepts pattern.
          repo_path (Path): Local git repository to query release versions.

        Returns:
          list<ReleaseVersion>: Matching release versions.
        """
        with self.m.context(cwd=repo_path):
            tags = self.m.git(
                f"get release versions on {ref}",
                "--no-pager",
                "tag",
                "--merged",
                ref,
                stdout=self.m.raw_io.output_text(),
            ).stdout
        matches = re.findall(
            r"releases/" + ReleaseVersion.get_regexp(date=date),
            tags,
            re.MULTILINE,
        )
        return [
            ReleaseVersion(major=major, date=date, release=release, candidate=candidate)
            for major, date, release, candidate in matches
        ]

    def lookup_builds(self, builders, revision, remote):
        """
        Lookup release builds for a revision.

        Args:
          builders (seq(str)): A sequence of fully-qualified builder names.
          revision (str): The desired revision of the builds.
          remote (str): Remote repository URL.
        """
        with self.m.step.nest("lookup builds") as presentation:
            buildset = self._BUILDSET_TEMPLATE.format(
                stripped_https_remote=remote.replace("https://", ""),
                revision=revision,
            )
            for builder in builders:
                build_id = self.m.buildsetlookup(
                    step_name=f"lookup {builder}",
                    builder=builder,
                    buildset=buildset,
                    # We want to show links to builds as soon as they exist. Any
                    # status is acceptable.
                    build_status=common_pb2.STATUS_UNSPECIFIED,
                    retries=30,
                    interval=60,
                )
                presentation.links[builder] = self.m.buildbucket.build_url(
                    build_id=build_id
                )

    def ref_to_release_version(self, ref, repo_path):
        """Convert a ref to a release version.

        Args:
          ref (str): Target git ref.
          repo_path (Path): Local git repository to describe ref in.

        Returns:
          ReleaseVersion|None: the ref's associated release version. None if
            the ref has no associated release version.

        Raises:
          StepFailure: input ref is not a valid release version.
        """
        with self.m.context(cwd=repo_path):
            tags = self.m.git.describe(
                step_name="map ref to release version",
                commit=ref,
            )
        if not tags:
            return None
        tag = tags[0]

        try:
            return ReleaseVersion.from_string(tag.replace("releases/", ""))
        except AssertionError:
            # Tag is not a release version.
            return None

    def get_branches(self, repo_path, remotes=False):
        """Get release branches.

        Args:
          repo_path (Path): Local git repository.
          remotes (bool): If set, return remote branches only. Otherwise, return
            local branches only.

        Returns:
          list(str): A list of release branches.
        """
        with self.m.context(cwd=repo_path):
            branches = self.m.git.branch(step_name="get branches", remotes=remotes)
        return [b for b in branches if self.validate_branch(b)]

    def shorten_revision(self, revision):
        """Shorten a revision.

        Args:
          revision (str): A git revision SHA1.

        Returns:
          str: Shortened revision.
        """
        return revision[: ReleaseApi._REVISION_LENGTH]

    def validate_branch(self, branch):
        """Validate branch name.

        Args:
          branch (str): Branch name to validate.

        Returns:
          bool: True if branch name is valid, otherwise False.
        """
        return bool(re.compile(r"^releases/[^/]+$").match(branch))

    def get_milestone_from_branch(self, branch, prefix):
        """Get the milestone number from a milestone branch, if it is a
        milestone branch.

        Args:
          branch (str): Branch name.

        Returns:
          int: Milestone number, or -1 if the branch is not a milestone branch.
        """
        m = re.match(r"^releases/{prefix}([0-9]+)$".format(prefix=prefix), branch)
        return int(m.group(1)) if m else -1

    def set_output_properties(
        self,
        presentation,
        release_revision,
        release_version,
        remote,
    ):
        """
        Set output properties for a release. This may be used for presentation
        purposes following a successful release operation, e.g. snap or
        cherry-pick.

        Args:
          presentation (Step): Step to attach properties and links to.
          release_revision (str): Git revision corresponding to a release version.
          release_version (ReleaseVersion): Release version.
          remote (str): Remote repository URL.
        """
        presentation.properties["release_version"] = release_version.tag_name
        presentation.properties["release_revision"] = release_revision
        presentation.links["release_version"] = (
            f"{remote}/+log/{release_version.tag_name}"
        )
