# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for linking test centric dashboard to Gerrit CLs"""

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/gerrit",
    "recipe_engine/buildbucket",
    "recipe_engine/time",
    "recipe_engine/url",
]

BASE_URL = "https://goto2.corp.google.com/fuchsia-cl-tests"
GO_LINK = "go/fuchsia-cl-tests"


def RunSteps(api):
    # Create dashboard link
    gerrit_change = api.buildbucket.build.input.gerrit_changes[0]
    current_time_in_utc = api.time.utcnow()
    dashboard_link = add_parameters_to_url(
        api,
        BASE_URL,
        gerrit_change.host,
        gerrit_change.change,
        gerrit_change.patchset,
        current_time_in_utc,
    )

    # create comment on CL with dashboard link
    comment = f"Peruse test data and search for tests at: [{GO_LINK}]({dashboard_link})"
    api.gerrit.set_review(
        "add dashboard link in new comment",
        change_id=gerrit_change.change,
        revision=gerrit_change.patchset,
        host=gerrit_change.host,
        message=comment,
        notify="NONE",
        ignore_automatic_attention_set_rules=True,
    )


def add_parameters_to_url(api, base_url, host, change, patchset, timestamp):
    script_params = {
        "host": host,
        "change": str(change),
        "patchset": str(patchset),
        "start_timestamp": str(timestamp),
    }
    script_params_list = [
        ("p", key + ":" + value) for key, value in script_params.items()
    ]
    completed_url = base_url + "?" + api.url.urlencode(script_params_list)
    return completed_url


def GenTests(api):
    yield api.buildbucket_util.test(
        "basic",
        tryjob=True,
    )
