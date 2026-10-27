#!/usr/bin/env bash
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

set -euxo pipefail

target_ref="${1:-}"

tmp_dir="$(mktemp -d)"
trap 'rm -rf "${tmp_dir}"' EXIT

git clone https://fuchsia.googlesource.com/fuchsia "${tmp_dir}/fuchsia"
cd "${tmp_dir}/fuchsia"

if [[ -n "${target_ref}" ]]; then
  git fetch origin "${target_ref}"
  git checkout FETCH_HEAD
fi

./scripts/fx set minimal.x64
./scripts/fx build
