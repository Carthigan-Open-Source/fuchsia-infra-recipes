# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from google.protobuf import text_format as textpb
from recipe_engine import recipe_api

import re

class TextProtoApi(recipe_api.RecipeApi):
    """API for working with textproto files."""

    class ParseError(Exception):
        pass

    def __init__(self, *args, **kwargs):
        super(TextProtoApi, self).__init__(*args, **kwargs)

    def load_from_gitiles(self, path, Type):
        """Loads a textproto message from Gitiles.

        The Gitiles host, project, and ref are inferred from the Buildbucket
        build input. This works whether the input is a GerritChange or a
        GitilesCommit.

        Args:
          path (string): The path to the file relative to the project root.
          Type: The text_format.Message type to load the proto into.

        Returns:
          The string contents of the spec file.

        Raises:
          AssertionError if no Buildbucket build input is provided.
          ParseError if the text proto fails to parse into the given Type.
          UrlApi.HTTPError on HTTP failure if not an infra step.
          UrlApi.InfraHTTPError on HTTP failure if an infra step.
        """
        textproto = self._fetch_file_contents_from_gitiles(path)
        try:
            return textpb.Merge(textproto, Type())
        except Exception as ex:
            raise TextProtoApi.ParseError(ex)

    def _fetch_file_contents_from_gitiles(self, path):
        """Fetches raw file contents from Gitiles.

        The Gitiles host, project, and ref are inferred from the current
        Buildbucket build input. This works whether the input is a GerritChange
        or a GitilesCommit.

        Args:
          path (string): The path to the file relative to the project root.

        Returns:
          The string contents of the spec file.

        Raises:
          AssertionError if no Buildbucket build input is provided.
          UrlApi.HTTPError on HTTP failure if not an infra step.
          UrlApi.InfraHTTPError on HTTP failure if an infra step.
        """
        build_input = self.m.buildbucket.build.input
        if build_input.gerrit_changes:
            change = build_input.gerrit_changes[0]
            gitiles_ref = self._gerrit_change_gitiles_ref(change)
        else:
            assert build_input.gitiles_commit, "build input is missing!"
            change = build_input.gitiles_commit
            gitiles_ref = self._gitiles_commit_gitles_ref(change)

        host = re.sub(
          pattern='-review.googlesource.com',
          repl='.googlesource.com',
          string=change.host,
        )
        return self.m.gitiles.fetch(
            host=host,
            project=change.project,
            ref=gitiles_ref,
            path=path,
        )

    def _gitiles_commit_gitles_ref(self, gitiles_commit):
        return gitiles_commit.id

    def _gerrit_change_gitiles_ref(self, gerrit_change):
        changeno = str(gerrit_change.change)
        patchset = gerrit_change.patchset
        return 'refs/changes/{}/{}/{}'.format(changeno[-2:], changeno, patchset)
