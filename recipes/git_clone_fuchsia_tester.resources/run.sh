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

# Check out an arbitrary old commit that supported `fx sync`.
git checkout 2d0e8f83d919b0761110f1a55a284f25108f8230
./scripts/fx set minimal.x64

if [[ ! -d third_party/pigweed/src || ! -e third_party/pigweed/src/.git ]]; then
  echo "ERROR: third_party/pigweed/src/ is not checked out" >&2
  exit 1
fi
# Ensure `fx set` fetched the correct version of pigweed.
pigweed_rev="$(git -C third_party/pigweed/src rev-parse HEAD)"
if [[ "${pigweed_rev}" != "dd2d565e04eabf8aef0f8318e63cbf481f4b3826" ]]; then
  echo "ERROR: Expected third_party/pigweed/src/ at dd2d565e04eabf8aef0f8318e63cbf481f4b3826, got ${pigweed_rev}" >&2
  exit 1
fi

if [[ -n "${target_ref}" ]]; then
  git fetch origin "${target_ref}"
  git checkout FETCH_HEAD
else
  git checkout origin/main
fi

# Even though we've moved to a new commit, we should be able to `fx build`
# directly.
./scripts/fx build
