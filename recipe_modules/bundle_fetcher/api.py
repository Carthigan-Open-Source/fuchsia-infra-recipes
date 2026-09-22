# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING

from recipe_engine import recipe_api

if TYPE_CHECKING:  # pragma: no cover
    from . import DEPS


class BundleFetcherApi(recipe_api.RecipeApi):
    """APIs for interacting with the bundle_fetcher tool."""

    m: DEPS

    def __call__(self, *args, **kwargs):
        name = kwargs.pop("name", "bundle_fetcher")
        return self.m.step(
            name, [self._bundle_fetcher_path] + list(args or []), **kwargs
        )

    @property
    def _bundle_fetcher_path(self):
        # Built as "tools/bundle_fetcher:host" via the host_prebuilts-x64-foo
        # builders.
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/tools/bundle_fetcher/${platform}",
        )

    def product_list(self, build_ids, gcs_bucket, out_dir, product_bundles=None):
        """Downloads and updates product manifests to contain the transfer URIs
        and stores them in the out directory.

        This is for the Product Bundle v2+ interface.
        See: go/fuchsia-pbv2-bundle-fetcher

        Args:
          build_ids (list(int)): List of build ids to retrieve product manifests for.
          gcs_bucket (str): Bucket from which to read the files from.
          out_dir (Path): Out directory to write the product bundles manifest to.
          product_bundles (list(str)|None): List of product bundles to write to the
              output manifest.
        """
        args = [
            "product-list",
            "-build_ids",
            ",".join(str(b) for b in build_ids),
            "-bucket",
            gcs_bucket,
            "-out_dir",
            out_dir,
        ]
        if product_bundles:
            args.extend(["-product_bundles", ",".join(product_bundles)])
        return self(*args)
