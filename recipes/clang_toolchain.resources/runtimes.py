# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Script to emit runtimes.json for Clang toolchain"""

import argparse
import json
import sys


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument(
      '--resource-dir', required=True, help='Clang resource directory')
  parser.add_argument(
      '--manifest',
      action='store_const',
      const=True,
      default=False,
      help='Emit old manifest format instead of JSON')
  parser.add_argument(
      'targets',
      metavar='TUPLE...',
      nargs='+',
      help='--target=TUPLE values to support')
  args = parser.parse_args()

  runtimes = []
  for target in args.targets:
    runtime_dir = '{resource_dir}/{target}/lib'.format(
        resource_dir=args.resource_dir, target=target)
    cxx_lib_dir = '{target}/c++'.format(target=target)
    manifest = {}
    for mode_ldflags in [[], ['-static-libstdc++']]:
      for mode_cflags, mode_multilib, mode_runtimes in [
          ([], '', []),
          (['-fsanitize=address'], 'asan/', ['libclang_rt.asan.so']),
          (['-fsanitize=undefined'], '', ['libclang_rt.ubsan_standalone.so']),
      ]:
        runtime = [
            {
                'soname': soname,
                'dist': runtime_dir + '/' + soname,
                # TODO(mcgrathr): debug?
            } for soname in mode_runtimes
        ]
        for lib in runtime:
          manifest['lib/' + lib['soname']] = lib['dist']
        if not mode_ldflags:
          cxx_lib = [
              {
                  'soname': soname,
                  'dist': cxx_lib_dir + '/' + mode_multilib + soname,
                  # TODO(mcgrathr): debug?
              }
              for soname in ['libc++.so.2', 'libc++abi.so.1', 'libunwind.so.1']
          ]
          runtime.extend(cxx_lib)
          for lib in cxx_lib:
            manifest['lib/' + mode_multilib + lib['soname']] = lib['dist']

        runtimes.append({
            'target': target,
            'cflags': mode_cflags,
            'ldflags': mode_ldflags,
            'runtime': runtime,
        })

    if args.manifest:
      sys.stdout.write(''.join(
          sorted('%s=%s\n' % x for x in manifest.iteritems())))
    else:
      json.dump(runtimes, sys.stdout, indent=2, sort_keys=True)

  return 0


if __name__ == '__main__':
  sys.exit(main())
