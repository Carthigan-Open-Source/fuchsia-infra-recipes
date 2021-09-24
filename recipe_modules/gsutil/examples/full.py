# Copyright 2013 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/gsutil",
    "recipe_engine/path",
]


def RunSteps(api):
    bucket = "example"

    api.gsutil.upload_namespaced_file(
        bucket,
        api.path["cleanup"].join("file"),
        api.gsutil.join("path", "to", "file"),
        metadata={
            "Test-Field": "value",
            "Remove-Me": None,
            "x-custom-field": "custom-value",
            "Cache-Control": "no-cache",
        },
        unauthenticated_url=True,
        options={"parallel_composite_upload_threshold": "50M"},
    )

    api.gsutil.upload_namespaced_directory(
        bucket,
        api.path["cleanup"].join("dir"),
        "subpath",
        gzip_exts=["html"],
    )
    api.gsutil.upload_namespaced_directory(
        bucket,
        api.path["cleanup"].join("dir"),
        "subpath",
        rsync=False,
        gzip_exts=["html"],
    )

    api.gsutil.copy(bucket, "foo", bucket, "bar", recursive=True)
    api.gsutil.download(bucket, "foo", "tmp/", recursive=True)

    api.gsutil.unauthenticated_url("https://storage.cloud.google.com/foo/bar")

    dir_url = api.gsutil.namespaced_directory_url("bucket", "foo")
    assert dir_url.endswith("builds/8945511751514863184/foo"), dir_url


def GenTests(api):
    yield api.buildbucket_util.test("basic")
