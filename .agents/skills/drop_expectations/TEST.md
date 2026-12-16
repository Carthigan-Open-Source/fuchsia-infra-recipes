# Testing drop-expectations Skill

This document provides instructions on how to verify that the
`drop-expectations` skill triggers correctly in agent sessions.

## Setup

1. **Start a fresh agent session** (or clear context) to ensure no prior
   knowledge bias.
2. Ensure you are in the a recipes repository root.

## Test Cases

Run the following prompts and verify the agent's behavior.

### 1. Migrating an Existing Recipe Test
**Prompt:**
> "Migrate the tests in `recipes/bazel.py` from golden expectations to
> assertion-style tests and drop expectations."

**Expected Behavior:**
- **Skill Trigger:** The agent loads
  `.agents/skills/drop_expectations/SKILL.md`.
- **Tool Execution:** The agent invokes `diff_expectations.py` on
  `recipes/bazel.expected`.
- **Assertion Standards:** The agent avoids over-asserting internal plumbing,
  and asserts key milestone / CLI flag differences.

### 2. Scaffolding Assertions for a New Recipe
**Prompt:**
> "I just added a new recipe `recipes/my_tool.py`. Generate focused assertion
> tests for it and drop expectations."

**Expected Behavior:**
- **Skill Trigger:** The agent loads
  `.agents/skills/drop_expectations/SKILL.md`.
- **Tool Execution:** The agent trains temporary expectations, runs
  `diff_expectations.py`, writes focused contract assertions into `GenTests`,
  and drops expectations.

### 3. General Recipe Refactoring (Negative Test)
**Prompt:**
> "Refactor the error handling logic in `recipe_modules/checkout/api.py`."

**Expected Behavior:**
- **Skill Trigger:** The agent should **not** load `drop-expectations/SKILL.md`
  (it is not a test expectation migration task).

## Troubleshooting

If the skill does not trigger:
1. Verify the prompt clearly mentions "drop expectations", "migrate
   expectation", or "assertion tests".
2. Check that `.agents/skills/drop_expectations/SKILL.md` has valid
   frontmatter.
