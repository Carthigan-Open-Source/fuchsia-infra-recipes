# Copyright 2013 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    'git',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/path',
    'recipe_engine/platform',
    'recipe_engine/properties',
    'recipe_engine/raw_io',
    'recipe_engine/step',
    'recipe_engine/time',
]


def RunSteps(api):
  url = 'https://fuchsia.googlesource.com/fuchsia.git'

  api.git.checkout(
      url,
      path=api.properties.get('path'),
      ref=api.properties.get('revision'),
      recursive=True,
      submodules=True,
      submodule_force=True,
      remote=api.properties.get('remote'),
      checkout_file=api.properties.get('checkout_file'),
      cache=api.properties.get('cache'))

  root_dir = api.properties.get('path') or api.path['start_dir'].join('fuchsia')

  with api.context(cwd=root_dir):
    api.git.get_hash()
    api.git.get_remote_url('origin')
    api.git.get_timestamp()
    api.git.get_commit_message()
    api.git.get_commit_message(oneline=True)

    # You can invoke arbitrary command on api.git.
    api.git('status', config={'foo': 'bar'})

    # You can use api.git.rebase to rebase the current branch onto another one
    api.git.rebase('origin/master')

    # Get remote branch head if it exists.
    api.git.get_remote_branch_head(url=url, branch='master')

    # Get remote tag commit if it exists.
    api.git.get_remote_tag(url=url, tag='dummytag')

    # Add a new file
    api.file.write_text('drop file', root_dir.join('time.txt'),
                        str(api.time.time()))
    api.git('add', root_dir.join('time.txt'))

    # Commit the change
    api.git.commit('example change 1')

    # Commit the change with the file named explicitly
    api.git.commit('example change 2', files=[root_dir.join('time.txt')])

    # Commit the change with all tracked files
    api.git.commit('example change 3', all_tracked=True)

    # Commit the change with all tracked and untracked files
    api.git.commit('example change 4', all_files=True)

    patch_file = api.path['tmp_base'].join('git.patch')
    # Take the diff.
    api.git.diff()

    # Take the diff between the last 2 commits.
    api.git.diff(ref_base='HEAD^', ref='HEAD', patch_file=patch_file)

    # Apply a patch.
    api.git.apply(patch=patch_file)

    # Push it for review
    api.git.push('HEAD:refs/for/master')

  if api.properties.get('snap_ref'):
    # Snap branch to snap ref.
    api.git.snap_branch(
        url=url,
        snap_ref=api.properties.get('snap_ref'),
        branch=api.properties.get('branch'),
        message='example snap',
        path=api.properties.get('snap_path'),
        push=True,
    )


def GenTests(api):
  yield api.test('basic')
  yield api.test('basic_path') + api.properties(
      path=api.path['start_dir'].join('foo'))
  yield api.test('basic_ref') + api.properties(revision='refs/foo/bar')
  yield api.test('basic_branch') + api.properties(revision='refs/heads/testing')
  yield api.test('basic_hash') + api.properties(
      revision='abcdef0123456789abcdef0123456789abcdef01')
  yield api.test('basic_file') + api.properties(checkout_file='README.md')
  yield api.test('basic_cache') + api.properties(cache=True)
  yield api.test('basic_ref_cache') + api.properties(
      revision='refs/foo/bar', cache=True)
  yield api.test('basic_branch_cache') + api.properties(
      revision='refs/heads/testing', cache=True)
  yield api.test('basic_hash_cache') + api.properties(
      revision='abcdef0123456789abcdef0123456789abcdef01', cache=True)
  yield api.test('snap') + api.properties(
      snap_ref='5n4p',
      branch='snap_branch',
  )
  yield api.test('snap_path') + api.properties(
      snap_ref='5n4p',
      branch='snap_branch',
      snap_path=api.path['start_dir'].join('snap_workdir'),
  )
  yield api.test('snap_to_same_ref') + api.properties(
      snap_ref='deadbeef',
      branch='snap_branch',
  )
