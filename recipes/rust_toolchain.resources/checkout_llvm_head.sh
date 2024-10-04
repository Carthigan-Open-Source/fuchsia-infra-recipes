#!/bin/bash -ex
# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

repo="$1"
ref="$2"

if [ "llvm-project" != $(basename $(pwd)) ]; then
    echo "FATAL: Must be invoked from llvm-project directory"
    exit 1
fi

if [ "$(git remote | grep -F llvm | wc -l)" -ne "0" ]; then
    git remote remove llvm
fi
git remote add llvm "$repo"
git fetch llvm "$ref"
git checkout FETCH_HEAD
