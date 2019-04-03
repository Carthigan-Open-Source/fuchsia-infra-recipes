DEPS = [
    'infra/jiri',
    'infra/git',
    'infra/gerrit',
    'infra/gsutil',
    'recipe_engine/buildbucket',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/raw_io',
    'recipe_engine/source_manifest',
    'recipe_engine/step',
]

from recipe_engine.recipe_api import Property
from recipe_engine.config import List

PROPERTIES = {
    'checkout.repo':
        Property(
            param_name="repo",
            kind=str,
            help='Repo to checkout, build, and test',
            default=None),
    'checkout.project':
        Property(
            param_name="project",
            kind=str,
            help='Jiri remote manifest project',
            default=None),
    'checkout.manifest':
        Property(
            param_name="manifest",
            kind=str,
            help='Jiri manifest to use',
            default=None),
    'checkout.remote':
        Property(
            param_name="remote",
            kind=str,
            help='Remote manifest repository',
            default=None),
    'checkout.attributes':
        Property(
            param_name="attributes",
            kind=List(str),
            help='Attributes corresponding to optional packages or projects to checkout',
            default=()),
    'checkout.use_snapshot':
        Property(
            param_name="use_snapshot",
            kind=bool,
            help='Whether or not to checkout from a Jiri snapshot.'
            ' Snapshot is expected to be found at revision in repository.',
            default=False),
}
