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

    class NotFoundError(Exception):
        pass

    def __init__(self, *args, **kwargs):
        super(TextProtoApi, self).__init__(*args, **kwargs)

    def load_from_build_input(self, build_input, path, Type, branch='master'):
        """Loads a textproto message from the given Buildbucket build input.

        If the build input is for a gitiles commit, the Gitiles host, project,
        and ref are inferred from the build input and the spec is fetched from
        Gitiles. TODO(IN-1223): Resolve head for Gitiles commits also.

        If the build input is for a gerrit change, the project is cloned at HEAD
        and the change is rebased on top of that. The spec is then read from its
        local path. The HEAD revision is returned as well.

        Args:
          build_input (Buildbucket.Build): The Buildbucket build input.
          path (string): The path to the file relative to the project root.
          Type: A factory constructor text_format.Message type to load the proto
            into.

        Returns:
          head (string): The resolved HEAD revision if the input was a
            Gerrit change. None if it was a Gitiles commit.
          branch (string): The branch to fetch the spec from.
          spec (Type): The parsed proto API spec.

        Raises:
          AssertionError if no Buildbucket build input is provided.
          NotFoundError if the spec file could not be located.
          ParseError if the proto fails to parse into the given Type.
        """
        head = None
        build_input = self.m.buildbucket.build.input
        if build_input.gerrit_changes:
          change = build_input.gerrit_changes[0]
          textproto, head = self._read_file_from_gerrit_change(change, branch, path)
        else:
          assert build_input.gitiles_commit, "build input is missing!"
          change = build_input.gitiles_commit
          textproto = self._read_file_from_gitiles(change, path)

        if not textproto.strip():
          # Return parse error if the file is empty. google.protobuf considers
          # that a valid proto so this results in an empty spec otherwise.
          raise TextProtoApi.ParseError('file is empty')

        try:
            return head, textpb.Merge(textproto, Type())
        except Exception as e:
            raise TextProtoApi.ParseError(e)

    def _read_file_from_gerrit_change(self, change, branch, path):
      """Fetches raw file contents from a Gerrit change.

      Args:
        change: The Buildbucket build input's Gerrit change.
        path (string): The path to the file relative to the project root.

      Returns:
        The string contents of the file.

      Raises:
        NotFoundError if the file could not be located.
      """
      wd = self.m.path['start_dir'].join('textproto_api', change.project)
      changeno = str(change.change)
      patchset = change.patchset
      self.m.git.checkout(
          url="https://{}/{}".format(change.host, change.project),
          ref='refs/changes/{}/{}/{}'.format(changeno[-2:], changeno, patchset),
          remote='origin',
          path=wd,
          cache=False,
          submodules=False,
      )

      with self.m.context(cwd=wd):
        self.m.git('fetch', 'origin', branch)
        revision = self.m.git.get_hash(commit='FETCH_HEAD')
        self.m.git.rebase()

      path = wd.join(path)
      if not self.m.path.exists(path):
        raise TextProtoApi.NotFoundError(path)
      contents = self.m.file.read_text(name='read %s' % path, source=path)
      return contents, revision

    def _read_file_from_gitiles(self, change, path):
        """Fetches raw file contents from Gitiles.

        The Gitiles host, project, and ref are inferred from the current
        Buildbucket build input. This works whether the input is a GerritChange
        or a GitilesCommit.

        Args:
          path (string): The path to the file relative to the project root.

        Returns:
          The string contents of the file.

        Raises:
          NotFoundError if the url is not found.
        """
        host = re.sub(
          pattern='-review.googlesource.com',
          repl='.googlesource.com',
          string=change.host,
        )
        try:
          return self.m.gitiles.fetch(
              host=host,
              project=change.project,
              ref=change.id,
              path=path,
          )
        except (self.m.url.HTTPError, self.m.url.InfraHTTPError) as e:
          raise TextProtoApi.NotFoundError(e)
