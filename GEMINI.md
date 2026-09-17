# Project: Fuchsia Infra Recipes

## Background

This repository uses the recipes framework which lives at
<https://chromium.googlesource.com/infra/luci/recipes-py> and is documented at
<https://chromium.googlesource.com/infra/luci/recipes-py/+/HEAD/doc/user_guide.md>.

The entrypoint to a recipe is its `RunSteps` function. Each recipe also has a
`GenTests` function that generates unit tests, each of which runs `RunSteps`
with all subprocess results mocked out.

Recipes are not allowed to run any Python code that makes syscalls; instead,
any interactions with the filesystem or the internet must be done by calling
`api.step(name, [<command>])` to run a subprocess.

Aside from the Python standard library and third party packages, recipes don't
share code via imports. Instead, shared recipe code is defined in a recipe
module under the recipe_modules directory. A recipe can import a recipe module
by listing the module in its DEPS dataclass. Then the module will be accessible
via the `api` object that's passed to RunSteps.

For example, a call to a `api.foo.bar()` function in a recipe's `RunSteps`
function calls the `bar` method of the `recipe_api.RecipeApi` subclass
defined in `recipe_modules/foo/api.py`. Any recipe module that a recipe calls
must also be listed in the recipe's `DEPS` dataclass, e.g.:

```python
from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import foo as foo_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    foo: foo_module.API
```

In a recipe module, dependencies are injected via the `self.m` object instead of
`api`, but it works the same way - `self.m.foo.bar()` calls the `foo` recipe
module's `bar` method. The dependencies of recipe module `foo` are listed in the
`DEPS` dataclass in `recipe_modules/foo/__init__.py`.

On the other hand, a call to `api.foo.bar()` in a `GenTests` function refers to
the `bar` method in `recipe_modules/foo/test_api.py`. `test_api.py` files
provide helper functions for mocking results of various recipe steps. Modules
accessed in `GenTests` are listed in the recipe's `TEST_DEPS` dataclass:

```python
from dataclasses import dataclass

from recipe_engine import recipe_test_api

from RECIPE_MODULES.fuchsia import foo as foo_module


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    foo: foo_module.TEST_API
```

## Running tests

After making a code change, you can run unit tests by running
`./scripts/recipes-py-for-agent.sh test train -x`.

Note that that command also automatically updates the "expectation" golden
files. For pure refactorings with no expected behavior changes, such as function
renamings, use `./scripts/recipes-py-for-agent.sh test run -x` instead, which
not only runs the tests but also asserts that the expectation files are
unaffected by the code changes.

(`scripts/recipes-py-for-agent.sh` is a wrapper around `recipes.py` that adds
necessary directories to `PATH` for running recipe commands locally. Agents
should ALWAYS use `scripts/recipes-py-for-agent.sh` in place of `recipes.py`).

## Formatting

After making changes, run `shac check` to run linting steps, and fix any errors.

This doesn't need to be run after every modification, only after completing a
series of modifications before exiting.

## Comments

Do not add numbers to code comments (e.g. `# 1. Checkout`, `# 2. Build`).
Numbers are unhelpful and easily get stale as steps are added, deleted, or
moved.

## Type annotations

Use Python type annotations where possible.

* Use 'list' and 'dict' instead of 'typing.List' and 'typing.Dict'
* Use 'from typing import ...' and 'from collections.abc import ...' instead
  of 'import typing' and 'import collections.abc'
* Prefer importing from 'collections.abc' over 'typing'
* Use 'from __future__ import annotations'
* Function and method arguments should use generic types if possible, like
  'Sequence'
* Return values should use specific types, like 'list'
* In most cases, don't hide type annotation imports under 'if TYPE_CHECKING:'
  * Yes:
      from typing import Callable
  * No:
      from typing import TYPE_CHECKING
      ...
      if TYPE_CHECKING:
          from typing import Callable
* Make sure any "if TYPE_CHECKING:" lines that do exist have a
    "# pragma: no cover" comment

## Recipe Engine Mechanics

### Build Output Properties

Step properties set on `presentation.properties` always propagate to the
top-level build output properties, regardless of how deeply nested the step is.

### Determinism (Time and Randomness)

Recipes must be deterministic to ensure tests can replay step results reliably.
Do not use standard Python libraries for time or randomness.

- Use `api.time.time()` instead of `time.time()`.
- Use `api.random` instead of the `random` module.

### Modifying Presentation After Step Completion

The result of `api.step()` is a live object. You can modify a step's
presentation (links, properties, status) even after the step has finished
execeuting, but only until the next step begins.

```python
step_result = api.step("run my tool", [...])
if error_condition:
    step_result.presentation.status = api.step.FAILURE
```
