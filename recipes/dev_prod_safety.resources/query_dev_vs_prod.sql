-- Copyright 2026 The Fuchsia Authors. All rights reserved.
-- Use of this source code is governed by a BSD-style license that can be
-- found in the LICENSE file.

-- Compare test pass/fail build counts between Prod (global.ci) and Dev
-- (global.dev.ci) across critical path builders, over the last
-- @lookback_hours hours. The recipe substitutes @lookback_hours before it
-- runs the query.

-- `cr-buildbucket.fuchsia.builds` is a view over
-- `cr-buildbucket.raw.completed_builds`, and it carries no partitioning of
-- its own. This query reads it two times, so without a bound each read scans
-- the whole build history. The bound below cut the cost of a 24 hour run from
-- 2.102 TB to 0.221 TB, and the run time from 38 s to 16 s, for the identical
-- result.
--
-- The margin of 48 hours covers a build that starts before the window and
-- reports its results inside the window.
WITH build_window AS (
  SELECT TIMESTAMP_SUB(
    TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL @lookback_hours HOUR),
    INTERVAL 48 HOUR
  ) AS earliest_create_time
),
critical_builders AS (
  SELECT DISTINCT b.builder.builder AS builder
  FROM `cr-buildbucket.fuchsia.builds` AS b, build_window AS w
  WHERE b.create_time >= w.earliest_create_time
    AND JSON_VALUE(b.input.properties, '$."$fuchsia/builder_tags".in_fuchsia_critical_path') = 'true'
),
raw_test_results AS (
  SELECT
    t.test_id,
    t.variant_hash,
    -- The Dev shard adds a "dev_builder": "true" key to the variant. As a
    -- result, the dev variant_hash is never equal to the prod variant_hash,
    -- even for the same test on the same builder. A join on variant_hash
    -- therefore matches nothing. Remove that one key to get a join key that
    -- is the same in both shards.
    TO_JSON_STRING(JSON_REMOVE(t.variant, '$.dev_builder')) AS variant_key,
    JSON_VALUE(t.variant, '$.test_environment') AS test_environment,
    t.status,
    -- Carried through so prod_agg and dev_agg can pick the most recent build.
    -- The WHERE clause below already reads this column, so it costs no extra
    -- scan.
    t.partition_time,
    -- The build that ran the test. For an Infra-level test this is always
    -- "build-<id>".
    t.invocation.id AS invocation_id
  FROM `luci-analysis.fuchsia.test_results` AS t
  WHERE t.partition_time >=
    TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL @lookback_hours HOUR)
    -- Keep every device type. The runner applies a 10% dev coverage gate per
    -- device type, which already drops the device types that do not have
    -- sufficient dev data. A hardcoded device list is not necessary and
    -- becomes stale when Infra adds or removes a device type.
    --
    -- A result with no test_environment is a build step (gn_gen, ninja,
    -- shac/*) and not a device test. This check groups by device type, so
    -- such a result cannot be used.
    AND JSON_VALUE(t.variant, '$.test_environment') IS NOT NULL
    -- Keep only the Infra-level tests, which carry the "test_case_count" tag.
    -- A child test case repeats the failure of its parent, so it is not an
    -- independent sample. This is the filter that flake_culprit_search.py
    -- uses. Reading the tags column adds about 0.2 TB to a 72 hour run.
    -- TODO(b/502613208): Update after go/fx-reorg-resultdb lands.
    AND EXISTS(
      SELECT 1 FROM UNNEST(t.tags) AS tag WHERE tag.key = 'test_case_count'
    )
),
joined_results AS (
  SELECT
    r.test_id,
    r.variant_hash,
    r.variant_key,
    r.test_environment,
    r.status,
    r.partition_time,
    b.builder.bucket AS bucket,
    b.builder.builder AS builder,
    CAST(b.id AS STRING) AS build_id
  FROM raw_test_results AS r, build_window AS w
  -- Join on the "build-<ID>" string that invocation.id already holds.
  INNER JOIN `cr-buildbucket.fuchsia.builds` AS b
    ON r.invocation_id = 'build-' || CAST(b.id AS STRING)
    AND b.create_time >= w.earliest_create_time
  INNER JOIN critical_builders AS cb ON cb.builder = b.builder.builder
),
prod_agg AS (
  SELECT
    test_id,
    variant_key,
    test_environment AS device_type,
    -- Prod variants never carry the dev_builder key, so variant_key
    -- determines variant_hash exactly here.
    ANY_VALUE(variant_hash) AS variant_hash,
    COUNT(DISTINCT IF(status = 'PASS', build_id, NULL)) AS pass_prod,
    -- CRASH and ABORT count as failures, as in query_bad_devices.sql. A dev
    -- change that makes a test crash, or time out, is a regression that this
    -- gate must catch. SKIP is not a failure, because the test did not run.
    COUNT(DISTINCT IF(status NOT IN ('PASS', 'SKIP'), build_id, NULL))
      AS fail_prod,
    -- The newest Prod build where this test passed. The report links it next
    -- to the failing Dev build, so a reader can compare the two runs without
    -- searching. The candidate filter needs pass_prod > 0, and joined_results
    -- drops a row with no build_id, so an anomaly always has this value.
    ARRAY_AGG(
      IF(status = 'PASS', build_id, NULL)
      IGNORE NULLS
      ORDER BY partition_time DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS latest_passed_prod_build_id
  FROM joined_results
  WHERE bucket = 'global.ci'
  GROUP BY test_id, variant_key, device_type
),
dev_agg AS (
  SELECT
    test_id,
    variant_key,
    test_environment AS device_type,
    COUNT(DISTINCT IF(status = 'PASS', build_id, NULL)) AS pass_dev,
    COUNT(DISTINCT IF(status NOT IN ('PASS', 'SKIP'), build_id, NULL))
      AS fail_dev,
    -- The newest Dev build where this test failed. This is the log the reader
    -- opens first. The candidate filter needs fail_dev > 0, so an anomaly
    -- always has this value.
    ARRAY_AGG(
      IF(status NOT IN ('PASS', 'SKIP'), build_id, NULL)
      IGNORE NULLS
      ORDER BY partition_time DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS latest_failed_dev_build_id,
    -- The Dev builder that ran this test. The variant holds the builder name,
    -- so one row has one builder. The report uses it to group the tests that
    -- failed together in the same Dev builds.
    ANY_VALUE(builder) AS dev_builder
  FROM joined_results
  WHERE bucket = 'global.dev.ci'
  GROUP BY test_id, variant_key, device_type
),
-- Per device type, how much of the Prod workload does the Dev shard also run?
-- Without this the report cannot tell the difference between "the Dev shard
-- is safe" and "there was no Dev data".
--
-- Two different numbers are needed, and QEMU-riscv64 shows why. Over seven
-- days, 80% of its test groups that run in Prod also ran in Dev, but Dev had
-- only 3.2% of the Prod runs. The Dev shard touches most of its tests, and
-- runs each of them very few times. The gate is stated in runs, so
-- dev_runs / prod_runs drives the gate. covered_groups is reported next to
-- it, because a reader who sees only the run ratio cannot tell a narrow shard
-- from a shallow one.
--
-- This reuses prod_agg and dev_agg, so it adds no scan of the base tables.
coverage_agg AS (
  SELECT
    p.device_type,
    COUNT(*) AS prod_groups,
    COUNTIF(d.test_id IS NOT NULL) AS covered_groups,
    SUM(p.pass_prod + p.fail_prod) AS prod_runs,
    SUM(COALESCE(d.pass_dev, 0) + COALESCE(d.fail_dev, 0)) AS dev_runs
  FROM prod_agg AS p
  LEFT JOIN dev_agg AS d
    USING (test_id, variant_key, device_type)
  GROUP BY p.device_type
  -- A device type whose results are all SKIP contributes no runs. Dropping it
  -- here keeps prod_runs > 0, so the runner divides by it without a guard.
  HAVING SUM(p.pass_prod + p.fail_prod) > 0
)
-- The result carries two kinds of row. row_kind tells them apart, because a
-- single query keeps the cost of one scan.
SELECT
  'DETAIL' AS row_kind,
  p.test_id,
  p.variant_hash,
  p.device_type,
  p.pass_prod,
  p.fail_prod,
  d.pass_dev,
  d.fail_dev,
  CAST(NULL AS INT64) AS prod_groups,
  CAST(NULL AS INT64) AS covered_groups,
  CAST(NULL AS INT64) AS prod_runs,
  CAST(NULL AS INT64) AS dev_runs,
  d.latest_failed_dev_build_id,
  p.latest_passed_prod_build_id,
  d.dev_builder
FROM prod_agg AS p
INNER JOIN dev_agg AS d
  USING (test_id, variant_key, device_type)
-- Return only the rows that the runner can use. The runner needs a prod
-- baseline (pass_prod > 0) and a dev failure (fail_dev > 0), and it discards
-- every other row. Without this filter the query returns one row for every
-- Infra-level test in prod. The runner applies the same filter again, so this
-- changes the size of the payload only, and not the result.
WHERE p.pass_prod > 0 AND d.fail_dev > 0

UNION ALL

SELECT
  'COVERAGE' AS row_kind,
  NULL AS test_id,
  NULL AS variant_hash,
  device_type,
  NULL AS pass_prod,
  NULL AS fail_prod,
  NULL AS pass_dev,
  NULL AS fail_dev,
  prod_groups,
  covered_groups,
  prod_runs,
  dev_runs,
  CAST(NULL AS STRING) AS latest_failed_dev_build_id,
  CAST(NULL AS STRING) AS latest_passed_prod_build_id,
  CAST(NULL AS STRING) AS dev_builder
FROM coverage_agg;
