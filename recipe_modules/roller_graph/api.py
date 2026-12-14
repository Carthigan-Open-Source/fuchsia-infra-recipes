# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Graph of which repositories roll into which other repositories."""

from __future__ import annotations

import collections
import functools
from collections.abc import Iterable, Mapping, Set
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from recipe_engine import recipe_api

if TYPE_CHECKING:
    from . import DEPS


class RollerGraph:
    """A directed graph with an edge from each roller's source to its destination.

    Repositories are identified by URLs normalized with
    RollerGraphApi.normalize_repo_url(), both in arguments and return values.
    """

    def __init__(self, edges: Mapping[str, Set[str]]) -> None:
        self._edges = edges

    def __bool__(self) -> bool:
        """Returns whether the graph contains any rollers."""
        return bool(self._edges)

    @functools.cache
    def reachable_dests(self, start_repo: str) -> frozenset[str]:
        """Returns all repositories reachable from start_repo, including itself."""
        visited: set[str] = {start_repo}
        queue: collections.deque[str] = collections.deque([start_repo])
        while queue:
            curr = queue.popleft()
            for next_repo in self._edges.get(curr, ()):
                if next_repo not in visited:
                    visited.add(next_repo)
                    queue.append(next_repo)
        return frozenset(visited)

    @functools.cache
    def minimal_common_dests(self, repo_a: str, repo_b: str) -> tuple[str, ...]:
        """Returns the earliest repositories where repo_a and repo_b converge.

        A repository is a common destination if it is reachable from (or equal
        to) both repo_a and repo_b. Minimal common destinations are the earliest
        convergence points, filtering out downstream repositories that are
        reachable from other common destinations.
        """
        all_common = self.reachable_dests(repo_a) & self.reachable_dests(repo_b)
        if not all_common:
            return ()

        # Collect all repositories downstream of any common destination.
        downstream: set[str] = set()
        for dest in all_common:
            # Any repo reachable in 1+ hops from `dest` is downstream.
            downstream.update(self.reachable_dests(dest) - {dest})

        # Earliest convergence points are those not downstream of any other
        # common point.
        return tuple(sorted(all_common - downstream))


class RollerGraphApi(recipe_api.RecipeApi):
    """Builds graphs of which repositories roll into which."""

    m: DEPS

    def create(self, rollers: Iterable[tuple[str, str]]) -> RollerGraph:
        """Returns a RollerGraph built from (source repo, dest repo) pairs."""
        edges: dict[str, set[str]] = collections.defaultdict(set)
        for source_repo, dest_repo in rollers:
            edges[self.normalize_repo_url(source_repo)].add(
                self.normalize_repo_url(dest_repo)
            )
        return RollerGraph(edges)

    def normalize_repo_url(self, repo: str) -> str:
        """Normalizes a Git repository URL into a canonical HTTPS form.

        SSO URLs are converted to HTTPS, "-review" is removed from the host, and
        trailing slashes and ".git" suffixes are removed from the path.
        """
        parsed_repo = urlparse(self.m.sso.sso_to_https(repo))
        host = (parsed_repo.hostname or "").replace("-review", "")
        path = parsed_repo.path.rstrip("/").removesuffix(".git")
        return f"https://{host}{path}"
