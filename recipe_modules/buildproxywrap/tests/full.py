# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/buildproxywrap",
]


def RunSteps(api):
    bpw = api.buildproxywrap.new_instance()
    bpw.env()
    bpw.ro_mounts()
    bpw.rw_mounts()
    bpw.auth_proxied_cmd(["foo", "bar"])
    bpw.proxied_step(
        "proxied step",
        ["foo", "bar"],
        ok_ret="any",
        timeout=60,
    )


def GenTests(api):
    yield api.test("default")
