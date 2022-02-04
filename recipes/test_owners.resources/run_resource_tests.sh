#!/usr/bin/env bash
# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# Run tests for resource scripts in this directory.

python3 -m unittest discover -s "$(dirname "${BASH_SOURCE[0]}")" -p "*.py"
