# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.go.chromium.org.luci.lucictx import sections as sections_pb2

DEPS = [
    "fuchsia/ninja",
    "fuchsia/resultdb_util",
    "recipe_engine/context",
    "recipe_engine/path",
]


def RunSteps(api):
    build_dir = api.path.start_dir
    api.resultdb_util.resultdb_filename  # pylint: disable=pointless-statement
    with api.resultdb_util.upload_to_resultdb(build_dir):
        api.ninja(
            "tests",
            [
                "check-clang",
                "check-llvm",
                "check-lld",
            ],
            build_dir=build_dir,
        )


def GenTests(api):
    luci_context = api.context.luci_context(
        realm=sections_pb2.Realm(name="proj:realm"),
        resultdb=sections_pb2.ResultDB(
            current_invocation=sections_pb2.ResultDBInvocation(
                name="invocations/inv",
                update_token="token",
            ),
            hostname="rdbhost",
        ),
    )
    yield api.test("basic") + luci_context
