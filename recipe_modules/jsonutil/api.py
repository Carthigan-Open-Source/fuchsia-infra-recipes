# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import re

from recipe_engine import recipe_api


class JsonUtilApi(recipe_api.RecipeApi):
    """JsonUtilApi contains JSON-related utilities."""

    def permissive_loads(self, text):
        """Extracts JSON from supplied text.

        The parsing is somewhat more permissive than the actual JSON spec; for
        example, commas are allowed after the last elements of arrays and
        objects.

        Args:
          text (str): Text containing a JSON string.

        Returns:
          A JSON object representing the extracted JSON string from the text.
        """
        # Strip any comma after the last element of an object or array.
        text = re.sub(r",(?=\s*[}\]])", "", text)
        try:
            return self.m.json.loads(text)
        except ValueError as e:
            raise self.m.step.StepFailure("failed to load JSON: %s" % str(e))
