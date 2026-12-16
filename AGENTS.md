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

More background on Fuchsia's recipe conventions is at go/fuchsia-recipe-docs.

## What belongs in a recipe

Recipes should contain only "glue" logic that runs sequences of high-level
commands. Recipe code is hard to test well, and large recipes with large
expectation files are hard for humans to review. If you find yourself writing
complex, self-contained, domain-specific logic, put it in a compiled tool that
the recipe runs as a subprocess instead:

* Logic that needs intimate knowledge of Fuchsia (the build system, test
  runners, etc.) belongs in a tool in fuchsia.git that's built as part of the
  Fuchsia build, if the recipe builds Fuchsia (e.g. `tefmocheck`, `botanist`).
* Infrastructure-specific logic belongs in a Go tool in
  <https://fuchsia.googlesource.com/infra/infra> (or its internal counterpart),
  which the recipe installs from CIPD.

Before writing a new recipe, check whether an existing recipe can already
support the use case, possibly with minor changes.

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

Expectation files are the main way recipe tests catch regressions, so always
inspect the expectation file diffs (`git diff -- '*.expected/*'`) after
training. Check that the change has the intended effect on the commands the
recipe runs and no unintended side effects. A diff appearing is not
interesting on its own; its contents are.

## Writing tests

Recipe tests run the whole recipe with every subprocess mocked out. Beyond
checking the final build status (`api.test()` expects success unless told
otherwise), they make no assertions about correctness unless you add them.
They're mostly useful for:

* Ensuring every code branch is free of syntax errors, typos, and bad variable
  names. The recipe engine requires 100% line coverage of all recipe code.
* Producing expectation files that show exactly which commands a recipe runs,
  so authors and reviewers can see the impact of a change.

### Write as few tests as possible, but cover every logical code path

Structure a recipe's tests so that every change to the recipe's behavior
affects **as few tests as possible, but always at least one** (by changing an
expectation file or failing an assertion).

Write the minimum number of tests needed to cover every logical code path,
i.e. both outcomes of each condition. 100% line coverage is required but not
sufficient (see below). Extra tests cost more than they're worth:

* They add little value, since tests mostly check that code runs, not that it
  behaves correctly.
* The test syntax (summing mock data onto `api.test()`, keying mocks by step
  name) is clunky and hard to read, so every extra test is a maintenance
  burden.
* The tests are fragile. Beyond expectation file diffs, they often break for
  reasons unrelated to correctness, e.g. when a step is renamed or reordered
  and its mock data no longer applies. More tests means more spurious
  failures to fix on every change.
* They slow down test runs and make every change touch many expectation
  files, which makes diffs hard to review.

Don't enumerate every combination of inputs. Independent (non-nested) branches
only need one test per branch. Given:

```python
def RunSteps(api: DEPS):
    if api.platform.is_mac:
        do_mac_specific_stuff()
    if not api.buildbucket_util.is_tryjob:
        api.cipd_util.upload_package(...)
```

Don't do this:

```python
def GenTests(api: TEST_DEPS):
    for platform in ["linux", "mac"]:
        yield (
            api.test(platform + "_ci")
            + api.platform.name(platform)
            + api.buildbucket.ci_build()
        )
        yield (
            api.test(platform + "_try")
            + api.platform.name(platform)
            + api.buildbucket.try_build()
        )
```

Do this instead:

```python
def GenTests(api: TEST_DEPS):
    yield (
        api.test("linux_ci")
        + api.platform.name("linux")
        + api.buildbucket.ci_build()
    )
    yield (
        api.test("mac_try")
        + api.platform.name("mac")
        + api.buildbucket.try_build()
    )
```

However, don't go further and collapse this into a single `mac_ci` test, even
though that would still give 100% line coverage (neither `if` has an `else`).
Every **logical** code path needs a test, including the path where a
condition is false. Otherwise, if someone deleted the `if api.platform.is_mac`
line, the Mac-specific logic would run unconditionally without changing any
test result, and the regression would only show up in production.

### Assertion-style tests

The repo is migrating from expectation files to assertion-style tests that use
`api.post_check()`, `api.post_process()`, and `DropExpectation`. Prefer
assertions for new tests. The same minimalism applies: assert only on the
behavior each test exists to prove, so that unrelated changes don't break it.
See the `drop_expectations` skill in `.agents/skills` for how to write these
and migrate existing tests.

## Style guide

`shac check` enforces part of the style guide (e.g. test names, recipe helper
naming, and function order in recipes), so fix whatever it reports. The rest
isn't enforced automatically.

Many existing recipes don't follow all of these conventions because fixing
them would ruin `git blame` history. Follow them in new code and large
refactors, but don't reformat existing code just to comply.

### Function naming and ordering

* In recipe modules, prefix private methods with an underscore
  (`_private_helper()`) to distinguish them from the module's public API. (In
  recipes, helpers have no leading underscore because everything besides
  `RunSteps` and `GenTests` is already private.)
* In classes (including `RecipeApi` subclasses), put `__dunder__` methods,
  properties, and public methods before private methods.
* When passing `api` or `self.m` to a helper function or class, name it `api`
  (or `self._api` for a private member). `scripts/cleanup_deps.py` relies on
  this naming to detect unused `DEPS`.

### Step naming

* Never use `.` in step names; the UI uses it to indicate nesting.
* Give steps unique names within a recipe run. The engine disambiguates
  duplicates by appending `(2)`, `(3)`, etc., which is unhelpful to readers
  and makes tests brittle, since step mock data is keyed by step name (e.g.
  `api.step_data("foo (2)", ...)`).
* Use lowercase (aside from acronyms like `URL`) and separate words with
  spaces, not underscores or hyphens (unless the step corresponds to a command
  with an underscore or hyphen in its name, like `apt-get`). E.g. `fetch remote
  URL`, not `Fetch Remote URL` or `fetch_remote_url`.
* Use `api.step.nest()` to group related steps, especially at the top level of
  `RunSteps` and for steps run in a loop, so the build UI stays readable. Don't
  over-nest: avoid burying important logs in deep nesting, and rename the step
  instead of nesting a single step.

### Recipe modules that wrap a CLI tool

Don't expose a general-purpose `__call__(self, name, args)` that passes
arbitrary arguments through to the tool. Instead, add a dedicated method per
subcommand with typed keyword arguments (e.g. `api.tool.subcmd(arg1=True)`) so
flags are validated in one place, and put shared logic in a private `_run()`
method.

`__call__` is fine for modules with a single main entrypoint that doesn't pass
through arbitrary flags (e.g. `api.symbolize()`).

### Prefer top-level properties over recipe module properties

Pass configuration as recipe (top-level) properties and plumb it explicitly
into recipe module calls (e.g. `api.checkout(remote=props.remote)`). Module
properties (`$fuchsia/<module>`) hide the fact that behavior is configurable
and introduce global mutable state.

Only use module properties when all of the following are true:

* The values are static: no recipe would plausibly want two different values
  within one build.
* The values are an implementation detail of the module that recipe readers
  don't need to know about.
* Plumbing them explicitly would take three or more layers of function calls
  or multiple layers of recipe modules.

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
executing, but only until the next step begins.

```python
step_result = api.step("run my tool", [...])
if error_condition:
    step_result.presentation.status = api.step.FAILURE
```

## Commit message footers and roller hygiene

When introducing or modifying commit message footers recognized by recipes or
CI (e.g. footers that control CQ, tryjobs, test selection, or build behavior,
such as `Build-Only: true`):

* **Update roller tag filters**: Consider whether to add the footer (with its
  trailing colon, e.g. `"Build-Only:"`, so `_match_tag` matches only footer
  keys rather than prose lines) to `FILTER_TAGS` in
  `recipe_modules/git_roll_util/api.py` so single-commit rollers do not leak
  developer or tryjob directives into roll commit messages.
* **Check downstream submit requirements**: If the footer has an associated
  Gerrit submit requirement (e.g. `No-Build-Only-Footer` in `All-Projects`),
  check whether automated submitters (`uploader:copybara-worker@google.com`,
  roller service accounts) or automated repos (`integration`) require an
  exemption in `All-Projects`.
* **Check Copybara label sanitization**: If the footer can appear in
  repositories synchronized by Copybara, ensure it is added to
  `labels_to_remove` (as the bare label name without a trailing colon, e.g.
  `"Build-Only"`, since `metadata.remove_label` matches `^<label>:.*`) in
  `_sanitize_integration_gerrit_labels` and `_sanitize_gerrit_labels` within
  Copybara config.
