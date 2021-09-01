# Copyright 2019 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/gcloud",
    "fuchsia/status_check",
]


def RunSteps(api):
    api.gcloud(
        "alpha",
        "remote-build-execution",
        "worker-pools",
        "list",
        "--project=goma-fuchsia",
        "--instance=default_instance",
    )
    api.gcloud("help")
    api.gcloud.container_image_exists("gcr.io/goma_fuchsia/fuchsia_linux/base")
    api.gcloud.patch_gcloud_invoker()
    api.gcloud.patch_gcloud_invoker()


def GenTests(api):
    yield api.status_check.test("example")
