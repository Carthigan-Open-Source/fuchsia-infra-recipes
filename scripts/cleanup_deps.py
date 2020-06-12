#!/usr/bin/env python
# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""
A hacky script to clean up recipe DEPS:
- Delete unused recipe DEPS (but not recipe module DEPS)
- Ensure all deps are prefixed with a repo name ('fuchsia', in this case)
- Sort all DEPS lists alphabetically
"""

import os
import re

# Deps with this comment after them will not be removed by this script.
NO_AUTOREMOVE = "# no-autoremove"


def main():
    cwd = os.getcwd()
    recipe_dirs = [os.path.join(cwd, "recipes"), os.path.join(cwd, "recipe_modules")]
    for directory in recipe_dirs:
        for subdir, _, files in os.walk(directory):
            for relpath in files:
                _, ext = os.path.splitext(relpath)
                if ext != ".py":
                    continue
                path = os.path.join(subdir, relpath)
                cleanup_file(path)


def cleanup_file(path):
    with open(path, "r") as f:
        original_lines = f.readlines()

    # The line number of the first dep.
    deps_start = -1
    # The line number of the line after the last dep.
    deps_end = -1
    # A mapping from dep name (e.g. "fuchsia/foo") to string representing the
    # import for that dep. If there's an associated comment on a separate line,
    # that string will also include the comment.
    new_deps = {}
    # The lines associated with the dep currently being parsed, including any
    # comment lines preceding the dep.
    current_dep_lines = []

    for i, original_line in enumerate(original_lines):
        line = original_line.strip()
        if line == "DEPS = [":
            deps_start = i + 1
            continue
        elif deps_start == -1:
            continue
        elif line == "]":
            deps_end = i
            break

        if line.startswith("#"):
            current_dep_lines.append(original_line)
            continue

        match = re.search(r'([\'|"])(?P<dep>\S+)\1,?\s*(?P<comment>\#.*)?$', line)
        if not match:
            print(line, path)
            current_dep_lines.append(original_line)
            continue

        comment = match.group("comment")
        dep = match.group("dep")

        # Delete the dep if it doesn't appear to be used in the file, unless it has
        # a `no-autoremove` comment.
        # TODO(olivernewman): We don't apply this to recipe module __init__.py
        # DEPS, which are harder to come up with a heuristic for since they may be
        # used across many files.
        dep_basename = dep.split("/")[-1]
        if comment != NO_AUTOREMOVE and os.path.basename(path) != "__init__.py":
            # This is a simple heuristic: for a dep "foo", consider it unused if
            # "api.foo" is found nowhere in the file.
            if not any("api.%s" % dep_basename in l for l in original_lines):
                current_dep_lines = []
                continue

        new_line = original_line
        new_dep = dep
        # Prepend the recipe repo name (assumed to be "fuchsia") if it's missing.
        if "/" not in dep:
            new_dep = "fuchsia/%s" % dep
            new_line = original_line.replace(dep, new_dep, 1)

        current_dep_lines.append(new_line)
        new_deps[new_dep] = "".join(current_dep_lines)
        current_dep_lines = []

    if deps_start == -1:
        # We didn't find a DEPS entry, so don't bother rewriting any files.
        return

    new_lines = original_lines[:]

    sorted_deps = []
    for dep, text in sorted(new_deps.items()):
        sorted_deps.append(text)

    new_lines[deps_start:deps_end] = sorted_deps

    with open(path, "w") as f:
        f.write("".join(new_lines))


if __name__ == "__main__":
    main()
