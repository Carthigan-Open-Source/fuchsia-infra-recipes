DEPS = [
    'fuchsia/status_check',
    'recipe_engine/buildbucket',
    'recipe_engine/properties',
    'recipe_engine/step',
    # swarming is only here due to an apparent bug in recipe engine:
    # deps listed at the top of a recipe aren't injected inside
    # GenTests().
    # TODO(garymm): Remove when fuchsia_perf is deleted.
    'recipe_engine/swarming',
]
