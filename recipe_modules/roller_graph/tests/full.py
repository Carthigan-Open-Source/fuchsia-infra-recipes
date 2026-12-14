# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import roller_graph as roller_graph_module
from RECIPE_MODULES.recipe_engine import assertions as assertions_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    assertions: assertions_module.API
    roller_graph: roller_graph_module.API


def RunSteps(api: DEPS) -> None:
    a = "https://host.googlesource.com/a"
    b = "https://host.googlesource.com/b"
    c = "https://host.googlesource.com/c"
    integration = "https://host.googlesource.com/integration"
    unrelated = "https://host.googlesource.com/unrelated"

    api.assertions.assertEqual(api.roller_graph.normalize_repo_url("sso://host/a/"), a)
    api.assertions.assertEqual(
        api.roller_graph.normalize_repo_url(
            "https://host-review.googlesource.com/a.git"
        ),
        a,
    )

    api.assertions.assertFalse(api.roller_graph.create([]))

    #   a --> c --> integration
    #   b ----^
    graph = api.roller_graph.create(
        [
            ("sso://host/a", "https://host-review.googlesource.com/c.git"),
            (b, c),
            (c, integration),
        ]
    )
    api.assertions.assertTrue(graph)
    api.assertions.assertEqual(graph.reachable_dests(a), {a, c, integration})
    api.assertions.assertEqual(graph.reachable_dests(unrelated), {unrelated})
    # integration is also a common destination, but it's downstream of c.
    api.assertions.assertEqual(graph.minimal_common_dests(a, b), (c,))
    # A repo that rolls into the other converges at the other.
    api.assertions.assertEqual(graph.minimal_common_dests(a, c), (c,))
    api.assertions.assertEqual(graph.minimal_common_dests(a, unrelated), ())


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic") + api.post_process(post_process.DropExpectation)
