# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Rust toolchain."""

from recipe_engine.recipe_api import Property

import re

DEPS = [
    'infra/git',
    'infra/gitiles',
    'infra/goma',
    'infra/jiri',
    'infra/macos_sdk',
    'infra/upload',
    'recipe_engine/cipd',
    'recipe_engine/context',
    'recipe_engine/isolated',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/platform',
    'recipe_engine/properties',
    'recipe_engine/python',
    'recipe_engine/raw_io',
    'recipe_engine/file',
    'recipe_engine/step',
    'recipe_engine/url',
]

TARGET_TO_ARCH = {
    'x64': 'x86_64',
    'arm64': 'aarch64',
}
TARGETS = TARGET_TO_ARCH.keys()

PLATFORM_TO_TRIPLE = {
    'linux-amd64': 'x86_64-unknown-linux-gnu',
    'linux-arm64': 'aarch64-unknown-linux-gnu',
    'mac-amd64': 'x86_64-apple-darwin',
}
PLATFORMS = PLATFORM_TO_TRIPLE.keys()

PROPERTIES = {
    'repository':
        Property(
            kind=str,
            help='Git repository URL',
            default='https://fuchsia.googlesource.com/third_party/rust'),
    'branch':
        Property(kind=str, help='Git branch', default='refs/heads/master'),
    'revision':
        Property(kind=str, help='Revision', default=None),
}

BUILD_CONFIG = '''
[llvm]
optimize = true
thin-lto = {thinlto}
ccache = "{gomacc}"
ninja = true
targets = "X86;AArch64"
cflags = "{cflags}"
cxxflags = "{cxxflags}"
ldflags = "{ldflags}"
use-libcxx = true

[build]
target = [{target}]
docs = false
extended = true
cargo-native-static = true

[install]
prefix = "{prefix}"
sysconfdir = "etc"

[rust]
optimize = true
channel = "nightly"
lld = true
llvm-libunwind = true

[dist]
'''

TARGET_CONFIG = '''
[target.{triple}]
cc = "{cc}"
cxx = "{cxx}"
ar = "{ar}"
ranlib = "{ranlib}"
'''


def RunSteps(api, repository, branch, revision):
  api.gitiles.ensure()
  api.goma.ensure()

  if not revision:
    revision = api.gitiles.refs(repository).get(branch, None)

  # TODO: factor this out into a host_build recipe module.
  host_platform = '%s-%s' % (api.platform.name.replace('win', 'windows'), {
      'intel': {
          32: '386',
          64: 'amd64',
      },
      'arm': {
          32: 'armv6',
          64: 'arm64',
      },
  }[api.platform.arch][api.platform.bits])

  with api.step.nest('ensure_packages'):
    with api.context(infra_steps=True):
      pkgs = api.cipd.EnsureFile()
      pkgs.add_package('infra/cmake/${platform}', 'version:3.9.2')
      pkgs.add_package('infra/ninja/${platform}', 'version:1.8.2')
      pkgs.add_package('infra/swig/${platform}', 'version:3.0.12')
      pkgs.add_package('fuchsia/clang/${platform}', 'goma')
      pkgs.add_package('fuchsia/sysroot/linux-amd64', 'latest', 'linux-amd64')
      pkgs.add_package('fuchsia/sysroot/linux-arm64', 'latest', 'linux-arm64')
      pkgs.add_package('fuchsia/sdk/core/${platform}', 'latest', 'sdk')
      cipd_dir = api.path['start_dir'].join('cipd')
      api.cipd.ensure(cipd_dir, pkgs)
      sdk_dir = cipd_dir.join('sdk')

  with api.context(infra_steps=True):
    rust_dir = api.path['start_dir'].join('rust')
    api.git.checkout(repository, rust_dir, ref=revision, recursive=True)

  # build rust
  staging_dir = api.path.mkdtemp('rust')
  build_dir = staging_dir.join('build')
  api.file.ensure_directory('build', build_dir)
  pkg_dir = staging_dir.join('rust')
  api.file.ensure_directory('create pkg_dir', pkg_dir)

  with api.macos_sdk(), api.goma.build_with_goma():
    host_triple = PLATFORM_TO_TRIPLE[host_platform]
    if api.platform.name == 'linux':
      host_sysroot = cipd_dir.join(host_platform)
    elif api.platform.name == 'mac':
      # TODO(IN-148): Eventually use our own hermetic sysroot as for Linux.
      step_result = api.step(
          'xcrun', ['xcrun', '--show-sdk-path'],
          stdout=api.raw_io.output(name='sdk-path', add_output_log=True),
          step_test_data=
          lambda: api.raw_io.test_api.stream_output('/some/xcode/path'))
      host_sysroot = step_result.stdout.strip()
    else:  # pragma: no cover
      assert False, "unsupported platform"

    targets = [
        'x86_64-fuchsia',
        'aarch64-fuchsia',
        'x86_64-unknown-linux-gnu',
        'aarch64-unknown-linux-gnu',
    ]
    if api.platform.is_mac:
      targets.append('x86_64-apple-darwin')

    config_toml = BUILD_CONFIG.format(
        prefix=pkg_dir,
        gomacc=api.goma.goma_dir.join('gomacc'),
        thinlto=str(not api.platform.is_mac).lower(),
        cflags='--sysroot=%s' % host_sysroot,
        cxxflags='--sysroot=%s' % host_sysroot,
        ldflags='--sysroot=%s' % host_sysroot +
        (' -L%s' % cipd_dir.join('lib')
         if api.platform.is_mac else ' -static-libstdc++'),
        target=', '.join('"%s"' % t for t in targets),
    )
    for target in targets:
      config_toml += TARGET_CONFIG.format(
          triple=target,
          cc=cipd_dir.join('bin', 'clang'),
          cxx=cipd_dir.join('bin', 'clang++'),
          ar=cipd_dir.join('bin', 'llvm-ar'),
          ranlib=cipd_dir.join('bin', 'llvm-ranlib'),
      )
      if 'fuchsia' not in target:
        config_toml += 'linker = "%s"\n' % cipd_dir.join('bin', 'clang++')

    config_file = build_dir.join('config.toml')
    api.file.write_text('write config.toml', config_file, config_toml)

    target_sysroots = {
        'aarch64-unknown-linux-gnu': cipd_dir.join('linux-arm64'),
        'x86_64-unknown-linux-gnu': cipd_dir.join('linux-amd64'),
    }
    if api.platform.is_mac:
      target_sysroots.update({
          'x86_64-apple-darwin': host_sysroot,
      })

    env = {
        'CFG_VERSION': revision,
        'RUST_BACKTRACE': 1,
    }

    for target, sysroot in target_sysroots.iteritems():
      triple_lower = target.replace('-', '_').lower()
      triple_upper = triple_lower.upper()
      env['CC_%s' % triple_lower] = cipd_dir.join('bin', 'clang')
      env['CXX_%s' % triple_lower] = cipd_dir.join('bin', 'clang++')
      env['CFLAGS_%s' % triple_lower] = ('--target=%s --sysroot=%s' % (
          target,
          sysroot,
      ))
      env['CXXFLAGS_%s' % triple_lower] = ('--target=%s --sysroot=%s' % (
          target,
          sysroot,
      ))
      env['LDFLAGS_%s' % triple_lower] = ('--target=%s --sysroot=%s' % (
          target,
          sysroot,
      ) + (' -fuse-ld=lld' if 'apple' not in target else ''))
      env['CARGO_TARGET_%s_AR' % triple_upper] = cipd_dir.join('bin', 'llvm-ar')
      env['CARGO_TARGET_%s_RUSTFLAGS' % triple_upper] = ' '.join([
          '-C link-arg=--target=%s' % target,
          '-C link-arg=--sysroot=%s' % sysroot,
      ] + (['-C link-arg=-fuse-ld=lld'] if 'apple' not in target else []))

    for gn_arch, tc_arch in TARGET_TO_ARCH.iteritems():
      target = '%s-fuchsia' % tc_arch
      triple_lower = target.replace('-', '_').lower()
      triple_upper = triple_lower.upper()
      env['CC_%s' % triple_lower] = cipd_dir.join('bin', 'clang')
      env['CXX_%s' % triple_lower] = cipd_dir.join('bin', 'clang++')
      env['CFLAGS_%s' % triple_lower] = ('--target=%s --sysroot=%s -I%s' % (
          target,
          sdk_dir.join('arch', gn_arch, 'sysroot'),
          sdk_dir.join('pkg', 'fdio', 'include'),
      ))
      env['CXXFLAGS_%s' % triple_lower] = ('--target=%s --sysroot=%s -I%s' % (
          target,
          sdk_dir.join('arch', gn_arch, 'sysroot'),
          sdk_dir.join('pkg', 'fdio', 'include'),
      ))
      env['LDFLAGS_%s' % triple_lower] = ('--target=%s --sysroot=%s -L%s' % (
          target,
          sdk_dir.join('arch', gn_arch, 'sysroot'),
          sdk_dir.join('arch', gn_arch, 'lib'),
      ))
      env['CARGO_TARGET_%s_AR' % triple_upper] = cipd_dir.join('bin', 'llvm-ar')
      env['CARGO_TARGET_%s_RUSTFLAGS' % triple_upper] = ' '.join([
          '-C link-arg=--sysroot=%s' % sdk_dir.join('arch', gn_arch, 'sysroot'),
          '-C link-arg=-L%s/lib' % sdk_dir.join('arch', gn_arch, 'sysroot'),
          '-C link-arg=-L%s' % sdk_dir.join('arch', gn_arch, 'lib'),
      ])

    env_prefixes = {'PATH': [cipd_dir, cipd_dir.join('bin')]}
    with api.context(cwd=build_dir, env=env, env_prefixes=env_prefixes):
      api.python(
          'rust install',
          rust_dir.join('x.py'),
          args=['install', '--config', config_file])

  api.upload.upload_isolated(pkg_dir)

  # package rust
  step_result = api.step(
      'rust version', [pkg_dir.join('bin', 'rustc'), '--version'],
      stdout=api.raw_io.output(),
      step_test_data=
      lambda: api.raw_io.test_api.stream_output('rustc 1.19.0-nightly (75b056812 2017-05-15)')
  )
  m = re.search(r'rustc ([0-9a-z.-]+)', step_result.stdout)
  assert m, 'Cannot determine Rust version'
  version = m.group(1)

  api.upload.cipd_package(
      'fuchsia/rust/${platform}',
      pkg_dir, [api.upload.DirectoryPath(pkg_dir)], {'git_revision': revision},
      repository=repository,
      extra_tags={'version': version})


def GenTests(api):
  revision = '75b05681239cb309a23fcb4f8864f177e5aa62da'
  for platform in ('linux', 'mac'):
    yield (api.test(platform) + api.platform.name(platform) + api.gitiles.refs(
        'refs', ('refs/heads/master', revision)))
    yield (api.test(platform + '_new') +
           api.platform.name(platform) + api.gitiles.refs(
               'refs', ('refs/heads/master', revision)) + api.step_data(
                   'cipd search fuchsia/rust/${platform} ' + 'git_revision:' +
                   revision, api.json.output({
                       'result': []
                   })))
