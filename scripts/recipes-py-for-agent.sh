#!/usr/bin/env bash
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# This is a wrapper around `recipes.py` that adds the necessary tools to the
# PATH before running it. It only works inside a go/fuchsia-infra-checkout that
# includes the "prebuilt" repository alongside the "recipes" repository.

set -euo pipefail

recipes_dir="$( dirname "$( dirname "${BASH_SOURCE[0]}" )" )"

tools_dir="${recipes_dir}/../prebuilt/tools"

if ! [ -d "${tools_dir}" ]; then
    echo "ERROR: No tools directory found at ${tools_dir}."
    echo "You are not inside a full go/fuchsia-infra-checkout."
    echo "This script requires a full infra checkout."
    exit 1
fi

export PATH="${tools_dir}:$PATH"
exec "${recipes_dir}/recipes.py" "$@"
