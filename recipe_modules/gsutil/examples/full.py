# Copyright 2013 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/gsutil",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/path",
]


def RunSteps(api):

    # Ensuring again should have no effect.

    local_file = api.path["cleanup"].join("file")
    bucket = "example"
    cloud_file = api.gsutil.join("path/", "to", "file/")

    upload_step = api.gsutil.upload(
        bucket,
        local_file,
        cloud_file,
        link_name="file_link",
        metadata={
            "Test-Field": "value",
            "Remove-Me": None,
            "x-custom-field": "custom-value",
            "Cache-Control": "no-cache",
        },
        unauthenticated_url=False,
        recursive=True,
        no_clobber=True,
    )

    api.gsutil.unauthenticated_url(upload_step.presentation.links["file_link"])

    # Upload in parallel.
    api.gsutil.upload(
        bucket,
        local_file,
        cloud_file,
        metadata={
            "Test-Field": "value",
            "Remove-Me": None,
            "x-custom-field": "custom-value",
            "Cache-Control": "no-cache",
        },
        unauthenticated_url=True,
        options={"parallel_composite_upload_threshold": "50M"},
        multithreaded=True,
        gzip_exts=["html"],
    )

    api.gsutil("cp", "gs://%s/some/random/path/**" % bucket, "gs://%s/staging" % bucket)

    api.gsutil(
        "cp",
        api.gsutil.normalize(
            "https://storage.cloud.google.com/" + bucket + "/" + cloud_file
        ),
        local_file,
        name="gsutil download url",
    )

    # Non-normalized URL.
    try:
        api.gsutil(
            "cp",
            api.gsutil.normalize("https://someotherservice.localhost"),
            local_file,
            name="gsutil download url",
        )
    except AssertionError:
        pass

    new_cloud_file = "staging/to/file"
    new_local_file = api.path["cleanup"].join("erang")
    api.gsutil("cp", "gs://%s/%s" % (bucket, new_cloud_file), new_local_file)

    private_key_file = "path/to/key"
    api.gsutil("signurl", private_key_file, bucket, cloud_file)
    api.gsutil("rm", "gs://%s/%s" % (bucket, new_cloud_file))

    api.gsutil("ls", "gs://%s/foo" % bucket)
    api.gsutil.copy(bucket, cloud_file, bucket, new_cloud_file, recursive=True)
    api.gsutil.download(bucket, cloud_file, "tmp/", recursive=True)

    api.gsutil("cat", "gs://%s/foo" % bucket)

    local_dir = api.path["cleanup"].join("dir_to_upload")
    new_cloud_dir = "path/to/dir"
    api.gsutil.rsync(
        bucket,
        local_dir,
        new_cloud_dir,
        recursive=True,
        gzip_exts=["html"],
        no_clobber=True,
    )


def GenTests(api):
    yield api.status_check.test("basic")
    yield api.status_check.test("tryjob_with_build_info") + api.buildbucket.try_build()
