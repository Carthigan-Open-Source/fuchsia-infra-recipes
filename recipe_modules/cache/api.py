# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api

if TYPE_CHECKING:
    from . import DEPS

# Name of the file whose presence indicates a corrupted cache.
#
# This name is load-bearing in some cases (e.g. it's referenced in some
# projects' .gitignore files) so it is not safe to change.
GUARD_FILE_NAME = ".GUARD_FILE"


class CacheApi(recipe_api.RecipeApi):
    m: DEPS

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._enabled = set()

    @contextmanager
    def guard(self, cache: str) -> Iterator[None]:
        """Context wrapping Swarming named cache writes.

        Ensures the named cache is purged if an error occurs during the context,
        which might cause the cache to become corrupted and break subsequent
        builds.
        """
        if cache in self._enabled:
            # It's redundant to reentrantly guard a cache - the contents are
            # already guaranteed to be uncorrupted, and a cleanup function is
            # already set up. But there may be valid uses cases - e.g. if a
            # helper function that gets called at multiple depths enters a
            # cache.
            yield
            return

        self._enabled.add(cache)

        cache_path = self.m.path.cache_dir / cache

        # The cache directory will be deleted in case of a failure, which would
        # break the recipe engine's assumption that the cwd always exists. So
        # prevent recipes from using a cache context *after* entering the cache
        # dir. It's fine to enter the cache dir within the cache context.
        cwd = self.m.context.cwd or self.m.path.start_dir
        if cache_path == cwd or cache_path in cwd.parents:
            raise ValueError(f"cwd is within the {cache} cache")

        guard_file = cache_path / GUARD_FILE_NAME
        if self.m.path.exists(guard_file):
            self._purge(cache, cache_path)
        if not self.m.path.exists(cache_path):
            self.m.file.ensure_directory(f"ensure {cache} cache dir", cache_path)
        self.m.file.write_raw(
            name=f"write {cache} cache guard file", dest=guard_file, data=b""
        )
        try:
            yield
        except:
            if not self.m.runtime.in_global_shutdown:
                try:
                    self._purge(
                        cache,
                        cache_path,
                        # Don't actually delete the files, just move them to a
                        # temporary directory and let Swarming handle the
                        # cleanup after the builder completes. This results in
                        # faster feedback about failures, since doing a full
                        # deletion can be slow (on the order of minutes) for
                        # large caches.
                        full_delete=False,
                    )
                except self.m.step.StepFailure:
                    # Don't let errors during purging override the error that
                    # triggered the purging in the first place.
                    pass
            raise
        else:
            self.m.file.remove(
                name=f"remove {cache} cache guard file", source=guard_file
            )
        finally:
            self._enabled.remove(cache)

    def _purge(
        self, cache: str, cache_path: config_types.Path, full_delete: bool = True
    ) -> None:
        """Atomically purge the named cache.

        Removing the cache directory in-place is not atomic because all of its
        contents need to be individually deleted before deleting the directory
        itself.

        Instead, we first move the cache into the cleanup directory (where it is
        guaranteed to be cleaned up after the recipe completes) and then make a
        best-effort attempt at deleting it from the cleanup directory to save
        disk space in case this is running during the setup of a cache having
        encountered a dirty cache from the previous build.
        """
        with self.m.step.nest(f"{cache} cache corrupted; purging"):
            new_path = self.m.path.mkdtemp(f"{cache}_cache_cleanup")
            self.m.file.move("move cache dir to cleanup", cache_path, new_path)
            # Moving into a temporary directory is sufficient to clean out the
            # cache, and the files will be deleted after the build completes.
            # However, by default we should explicitly delete all the files to
            # save disk space.
            if full_delete:
                self.m.file.rmtree("delete cache dir", new_path)
