DEPS = [
    'infra/bqupload',
    'infra/checkout',
    'infra/cloudkms',
    'infra/build',
    'infra/gerrit',
    'infra/git',
    'infra/gn',
    'infra/goma',
    'infra/gsutil',
    'infra/jiri',
    'infra/minfs',
    'infra/ninja',
    'infra/qemu',
    'infra/swarming',
    'infra/tar',
    'infra/testsharder',
    'infra/zbi',
    'recipe_engine/cipd',
    'recipe_engine/buildbucket',
    'recipe_engine/context',
    'recipe_engine/isolated',
    'recipe_engine/json',
    'recipe_engine/file',
    'recipe_engine/path',
    'recipe_engine/platform',
    'recipe_engine/properties',
    'recipe_engine/python',
    'recipe_engine/raw_io',
    'recipe_engine/step',
]

from recipe_engine.recipe_api import Property
from recipe_engine.config import ConfigGroup, Single, Enum

PROPERTIES = {
  '$infra/fuchsia': Property(
    help='Properties specifically for the fuchsia module',
    param_name='fuchsia_properties',
    kind=ConfigGroup(
      # Use custom Clang toolchain.
      clang_toolchain=ConfigGroup(
        type=Enum('cipd', 'isolated'),
        instance=Single(str)
      )
    ), default={},
  ),
  'test.swarming_expiration_timeout_secs' : Property(
      help='How long to wait for Swarming to find a bot on which to test',
      param_name='swarming_expiration_timeout_secs',
      kind=Single((int, float)),
      default=10*60,
    ),
}
