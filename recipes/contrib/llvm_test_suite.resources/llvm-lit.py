#!/usr/bin/env vpython
# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# TODO(fxbug.dev/121801): Upgrade to Python 3.
# [VPYTHON:BEGIN]
# python_version: "2.7"
# wheel <
#   name: "fuchsia/python/wheels/lit-py2"
#   version: "version:0.7.1"
# >
# [VPYTHON:END]

from lit import main

if __name__ == "__main__":
    main()
