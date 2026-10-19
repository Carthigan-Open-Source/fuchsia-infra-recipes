---
name: drop-expectations
description: Migrate LUCI Recipe tests from JSON expectation snapshots
  (.expected/*.json) to focused assertion-style tests, or scaffold assertions
  for new recipes.
---

# Drop Expectations & Recipe Assertion Testing

This skill guides the migration of LUCI Recipe tests from large
`.expected/*.json` golden snapshot files into focused, maintainable
assertion-style tests using `post_check`, `post_process`, and
`DropExpectation`. It also provides workflows to scaffold assertion tests for
brand-new recipes from Day 1 and retrofit missing assertions onto existing
assertion-based tests.

The goal is **NOT** to reproduce the golden file using assertions.
The goal is to **extract the behavioral contract** of each test and assert
only what matters.

---

## Core Principle

> **Don't translate the golden file.**
> **Extract the contract from the golden file.**

* **Golden tests answer**: *"What did the entire recipe execution look like?"*
* **Assertion tests answer**: *"What distinct behavior does this test prove?"*

Prefer assertions on **external observable side-effects and outcomes** rather
than internal implementation steps.

---

## Test Depth Tiering: Black-Box vs. White-Box

Before writing assertions, classify the recipe/module into one of two tiers:

### Tier 1: Peripheral Tool Recipes (e.g. `shac.py`, `envtest.py`)
* **Philosophy**: **Black-Box Contract Testing**.
* Focus strictly on final status, outputs, summary markdown, and external
  side-effects (e.g. uploaded URLs, written files, output properties).
* **Avoid** asserting internal helper steps (e.g. `read file`, `write file`,
  `git status`).
* Keep assertions minimal so harmless internal refactorings do not break tests.

### Tier 2: Core Infrastructure Modules (e.g. `checkout`, `orchestrator`)
* **Philosophy**: **White-Box Milestone Protection**.
* Foundational modules contain distinct sub-engines (cache manager,
  gitiles resolver, gerrit patcher, submodule synchronizer).
* In addition to external outputs, assert key **architectural milestones**
  (e.g. cache initialization, patch application, submodule sync) to ensure
  sub-components are invoked in the right order (see b/559121347).

---

## The Differential Analyzer (`scripts/diff_expectations.py`)

Do not guess assertions or hallucinate step names from thin air. A dedicated
deterministic analyzer script is bundled with this skill:

```bash
# Path relative to recipe repository root:
.agents/skills/drop_expectations/scripts/diff_expectations.py <expected_dir>
```

### Key Capabilities
1. **Suite-Level Matrix Analysis (Default)**:
   Extracts invariant common steps across all tests, the differential step
   matrix (which tests run each step and which tests skip it), output
   property differences, CLI command-line variations, and environment
   differences:
   ```bash
   .agents/skills/drop_expectations/scripts/diff_expectations.py <expected_dir>
   ```
2. **Top-Level Milestone Filter (`--top-level`)**:
   Filters out nested sub-steps (`a.b.c`) to focus exclusively on top-level
   milestone steps:
   ```bash
   .agents/skills/drop_expectations/scripts/diff_expectations.py \
     <expected_dir> --top-level
   ```
3. **Single Test Differential Profile (`--test <test_name>`)**:
   Isolates the differential profile for a single test case:
   - Steps unique to this test (strong `MustRun` candidates)
   - Shared differential steps run by this test
   - Steps skipped by this test that other tests run (strong `DoesNotRun`
     candidates)
   - CLI argument differences for this test (added/removed flags)
   - Output properties set in this test
   ```bash
   .agents/skills/drop_expectations/scripts/diff_expectations.py \
     <expected_dir> --test <name>
   ```
4. **Context Reduction & Pruning (`--prune-to <out_dir>`)**:
   Strips extraneous annotations, logs, and cost metadata from expectation
   JSONs, retaining only `name`, `cmd`, `env`, and `output_properties` to
   minimize token overhead:
   ```bash
   .agents/skills/drop_expectations/scripts/diff_expectations.py \
     <expected_dir> --prune-to /tmp/pruned
   ```

---

## Workflows

### Workflow A: Migrating Legacy Golden Tests (Drop Expectations)

1. **Step 1: Identify the Test's Intent**
   Articulate the one-sentence purpose: *"This test exists to verify that
   ______."*
2. **Step 2: Run the Differential Analyzer**
   Run `diff_expectations.py <expected_dir> --top-level` (or `--test <name>`)
   to extract the suite-level decision tree, milestone invariants, differential
   steps, output properties, and CLI flag variations.
3. **Step 3: Filter Out Transient Plumbing**
   Ask: *"If this step disappears, do I actually want CI to fail?"*
   - CIPD installation / package ensure -> **No** -> Do not assert.
   - Temp file path changed -> **No** -> Do not assert.
   - `--cache-dir` missing from `repo sync` -> **Yes** -> Assert with
     `StepCommandContains`.
   - Feature branch patch rebase step omitted -> **Yes** -> Assert with
     `MustRun`.
   - Build output property missing -> **Yes** -> Assert with `PropertyEquals`.
4. **Step 4: Symmetrical Clamping (Positive & Negative)**
   Ensure conditional switches have tests covering both branches:
   * **Cache enabled branch**:
     `MustRun('ensure cache')`, `StepCommandContains('sync', ['--cache-dir'])`
   * **Cache disabled branch**:
     `DoesNotRun('ensure cache')`
   * **Error handling branch**:
     `status='FAILURE'`, `MustRun('error_step')`
   * **Success fallback branch**:
     `MustRun('success_step')`, `DoesNotRun('error_step')`
5. **Step 5: Append `DropExpectation` and Delete Expectations**
   Add `api.post_process(post_process.DropExpectation)` to each test and remove
   the `.expected/*.json` files.
6. **Step 6: Verify and Lint**
   ```bash
   ./recipes.py test run --filter '<recipe_name>:*'
   shac check
   ```

---

### Workflow B: Scaffolding New Recipe Tests from Day 1

1. Write `RunSteps(api)` and declare test cases in `GenTests(api)` with input
   properties only (no assertions yet).
2. Run `./recipes.py test train --filter '<new_recipe>'` once to record a
   temporary execution trace.
3. Run `diff_expectations.py <new_recipe>.expected --top-level` to inspect the
   differential steps across tests and detect redundant test cases (0 diff =
   redundant inputs).
4. Write focused contract assertions into `GenTests(api)` using the
   differential steps, along with
   `api.post_process(post_process.DropExpectation)`.
5. Run `./recipes.py test train --filter '<new_recipe>'` again; the engine
   drops the temporary `.expected/` folder automatically.

---

### Workflow C: Retrofitting / Strengthening Existing Assertion Tests

1. Identify an existing recipe that already uses assertions and drops
   expectations, but may lack behavioral depth or negative assertions.
2. Temporarily remove or comment out `post_process.DropExpectation` in
   `GenTests(api)`.
3. Run `./recipes.py test train --filter '<recipe>'` to generate temporary
   expectation JSONs.
4. Run `diff_expectations.py <recipe>.expected` to inspect the full decision
   matrix and discover unasserted differential steps or output properties.
5. Add the missing assertions and restore `DropExpectation`.
6. Run `./recipes.py test train --filter '<recipe>'` again to re-drop the
   temporary expectation files.

---

## Common Anti-Patterns to Avoid

1. **The "DoesNotRun Everything" Trap**: Never assert `DoesNotRun` on 20
   unrelated steps. Only assert `DoesNotRun` on the specific alternative
   branch.
2. **Re-Snapshotting the Golden File**: Never write 30 `MustRun` calls checking
   every internal step. Assert 1-3 milestones and 1-2 differential outcomes.
3. **Empty / No-Op DropExpectations**: Never drop expectations with only
   `DropExpectation` and zero assertions unless the recipe has literally only
   one trivial step. Every test must prove its purpose.
