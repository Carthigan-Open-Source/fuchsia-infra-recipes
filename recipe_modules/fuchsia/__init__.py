DEPS = [
    'infra/checkout',
    'infra/cloudkms',
    'infra/build',
    'infra/experimental',
    'infra/gn',
    'infra/minfs',
    'infra/tar',
    'infra/testing',
    'infra/testsharder',
    'infra/zbi',
    'recipe_engine/buildbucket',
    'recipe_engine/cipd',
    'recipe_engine/context',
    'recipe_engine/isolated',
    'recipe_engine/json',
    'recipe_engine/file',
    'recipe_engine/path',
    'recipe_engine/platform',
    'recipe_engine/properties',
    'recipe_engine/raw_io',
    'recipe_engine/step',
    'recipe_engine/swarming',
]

from recipe_engine.recipe_api import Property
from recipe_engine.config import Single

PROPERTIES = {
    'test.swarming_expiration_timeout_secs':
        Property(
            help='How long to wait for Swarming to find a bot on which to test',
            param_name='swarming_expiration_timeout_secs',
            kind=Single((int, float)),
            default=10 * 60,
        ),
}
