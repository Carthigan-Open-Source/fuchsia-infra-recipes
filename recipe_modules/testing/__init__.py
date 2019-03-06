DEPS = [
    'infra/cloudkms',
    'infra/experimental',
    'infra/gsutil',
    'infra/minfs',
    'infra/tar',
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
    'recipe_engine/raw_io',
    'recipe_engine/step',
    'recipe_engine/swarming',
]

from recipe_engine.recipe_api import Property
from recipe_engine.config import Single

PROPERTIES = {
    'test.swarming_expiration_timeout_secs':
        Property(
            param_name='swarming_expiration_timeout_secs',
            kind=Single((int, float)),
            help='How long to wait for Swarming to find a bot on which to test',
            default=10 * 60),
    'test.swarming_io_timeout_secs':
        Property(
            param_name='swarming_io_timeout_secs',
            kind=Single((int, float)),
            help='How long to wait (in seconds) before killing the test'
            ' swarming task if there\'s no output being produced',
            default=3 * 60),
    'test.test_in_shards':
        Property(
            param_name='test_in_shards',
            kind=bool,
            help='Whether to run tests as shards',
            default=False),
    'test.run_tests':
        Property(
            param_name='run_tests',
            kind=bool,
            help='Whether to run target tests',
            default=False),
    'test.runtests_args':
        Property(
            param_name='runtests_args',
            kind=str,
            help='Shell-quoted string to add to the runtests commandline',
            default=''),
    'test.test_pool':
        Property(
            param_name='test_pool',
            kind=str,
            help='Swarming pool from which a test task will be drawn',
            default='fuchsia.tests'),
    'test.device_type':
        Property(
            param_name='device_type',
            kind=str,
            help='The type of device to execute tests on, if the value is'
            ' not QEMU it will be passed to Swarming as the device_type'
            ' dimension',
            default='QEMU'),
    'test.networking_for_tests':
        Property(
            param_name='networking_for_tests',
            kind=bool,
            help='Whether tests should have access to the network'
            ' (if True, will cause a failure if tryjob is True or'
            ' if device_type != QEMU)',
            default=False),
    'test.pave':
        Property(
            param_name='pave',
            kind=bool,
            help='Whether to pave images the device for testing. (Ignored if'
            ' device_type == QEMU)',
            default=True),
    'test.test_timeout_secs':
        Property(
            param_name='test_timeout_secs',
            kind=Single((int, float)),
            help='How long to wait until timing out on tests',
            default=40 * 60),
    'test.requires_secrets':
        Property(
            param_name='requires_secrets',
            kind=bool,
            help='Whether any plaintext needs to be supplied to the tests',
            default=False),
}
