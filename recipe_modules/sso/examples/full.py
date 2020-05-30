# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/sso",
    "fuchsia/status_check",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = {
    # Extra hosts are separate from hosts because hosts gets processed during
    # initialize() which can't fail in tests.
    "extra_hosts": Property(kind=List(str), default=()),
}


def RunSteps(api, extra_hosts):
    with api.step.nest("steps"):
        api.sso.initialize()
        api.sso.configure_insteadof("fuchsia")
        api.sso.configure_insteadof("sso://purple")
        api.sso.sso_to_https("sso://fuchsia/fuchsia.git")
        api.sso.sso_to_https("https://fuchsia/fuchsia")
        with api.step.defer_results():
            for host in extra_hosts:
                api.sso.configure_insteadof(host)


def GenTests(api):
    def props(*args, **kwargs):
        extra_hosts = kwargs.pop("extra_hosts", [])
        return api.properties(
            extra_hosts=extra_hosts, **api.sso.properties(*args, **kwargs)
        )

    yield api.status_check.test("basic") + props()

    yield (
        api.status_check.test("multiple")
        + props(hosts=["fuchsia", "fuchsia.googlesource.com"])
    )

    yield (
        api.status_check.test("bad", status="failure")
        + props(extra_hosts=[".fuchsia", "fuchsia.", "fuch_sia"])
        + props(extra_hosts=[".fuchsia", "fuchsia.", "fuch_sia", "fuch-sia"])
    )
