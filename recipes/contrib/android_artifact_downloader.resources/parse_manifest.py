#!/usr/bin/env vpython3
# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import argparse
import json
import sys
from xml.etree import ElementTree


# Prints a JSON object mapping project name to a dict with keys for "repository" and
# "revision", parsed from the given manifest.
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest")
    args = parser.parse_args()

    tree = ElementTree.parse(args.manifest)
    root = tree.getroot()

    remote = root.find("remote")
    assert remote is not None
    repo = remote.get("fetch")
    assert repo is not None
    revisions = {}
    for project in root.findall("project"):
        name = project.get("name")
        assert name is not None
        revisions[name] = {
            "revision": project.get("revision"),
            "repository": repo + name,  # repo already contains a trailing slash
        }
    print(json.dumps(revisions))


if __name__ == "__main__":
    sys.exit(main())
