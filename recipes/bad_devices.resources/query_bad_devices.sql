-- Copyright 2026 The Fuchsia Authors. All rights reserved.
-- Use of this source code is governed by a BSD-style license that can be
-- found in the LICENSE file.

-- BigQuery SQL query to fetch test execution telemetry for bad devices detection.
WITH daily_agg AS (
  -- Step 1: Aggregate raw test results into daily counts and capture latest failure IDs.
  SELECT
    (
      SELECT value
      FROM UNNEST(t.tags)
      WHERE key = 'swarming_bot_id'
      LIMIT 1
    ) AS bot_id,
    t.test_id,
    t.variant_hash,
    ANY_VALUE(t.project) AS project,
    ANY_VALUE(JSON_VALUE(t.variant, '$.builder')) AS builder,
    ANY_VALUE(JSON_VALUE(t.variant, '$.test_environment')) AS test_environment,
    DATE(t.partition_time) AS run_date,
    COUNTIF(t.status = 'PASS') AS passes,
    COUNTIF(t.status != 'PASS' AND t.status != 'SKIP') AS failures,
    COUNT(1) AS total_tasks,
    ARRAY_AGG(
      IF(
        t.status != 'PASS' AND t.status != 'SKIP',
        (SELECT value FROM UNNEST(t.tags) WHERE key = 'swarming_task_id' LIMIT 1),
        NULL
      )
      IGNORE NULLS
      ORDER BY t.partition_time DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS latest_failed_task_id,
    ARRAY_AGG(
      IF(
        t.status != 'PASS' AND t.status != 'SKIP',
        REGEXP_EXTRACT(t.invocation.id, r'build-(\d+)'),
        NULL
      )
      IGNORE NULLS
      ORDER BY t.partition_time DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS latest_failed_build_id
  FROM `luci-analysis.fuchsia.test_results` AS t
  LEFT JOIN `cr-buildbucket.fuchsia.builds` AS b
    ON SAFE_CAST(REGEXP_EXTRACT(t.invocation.id, r'build-(\d+)') AS INT64) = b.id
  WHERE
    t.partition_time >= TIMESTAMP_SUB(
      CURRENT_TIMESTAMP(),
      INTERVAL {lookback_days} DAY
    )
    -- Include all CI runs and test data from passing CQ builds.
    -- Passing CQ builds increase sample size while excluding software failure noise from broken author CLs.
    AND (
      (t.sources.changelists IS NULL OR ARRAY_LENGTH(t.sources.changelists) = 0)
      OR (ARRAY_LENGTH(t.sources.changelists) > 0 AND b.status = 'SUCCESS')
    )
    AND t.sources.is_dirty IS NOT TRUE
    -- Exclude virtual/emulator environments; focus on physical DUT hardware devices.
    AND JSON_VALUE(t.variant, '$.test_environment') IS NOT NULL
    AND JSON_VALUE(t.variant, '$.test_environment') NOT LIKE 'AEMU%'
    AND JSON_VALUE(t.variant, '$.test_environment') NOT LIKE 'QEMU%'
    AND JSON_VALUE(t.variant, '$.test_environment') NOT LIKE 'Linux%'
    AND JSON_VALUE(t.variant, '$.test_environment') NOT LIKE 'crosvm%'
  GROUP BY bot_id, test_id, variant_hash, run_date
  HAVING bot_id IS NOT NULL
),
bot_totals AS (
  -- Step 2: Calculate 30-day totals and filter for tests with >=1 fleet failure and >=2 peer bots.
  SELECT
    bot_id,
    test_id,
    variant_hash,
    ANY_VALUE(project) AS project,
    ANY_VALUE(builder) AS builder,
    ANY_VALUE(test_environment) AS test_environment,
    SUM(passes) AS total_passes,
    SUM(failures) AS total_failures,
    SUM(total_tasks) AS total_tasks,
    COUNT(DISTINCT run_date) AS num_days
  FROM daily_agg
  GROUP BY bot_id, test_id, variant_hash
  HAVING total_tasks >= 30 AND num_days >= 5
  QUALIFY
    SUM(total_failures) OVER (PARTITION BY test_id, variant_hash) > 0
    AND COUNT(DISTINCT bot_id) OVER (PARTITION BY test_id, variant_hash) >= 2
)
-- Step 3: Emit multi-day timeline for bots with failures, but compress 100% passing
-- peer bots into a single summary row. Emitting 30 days of rows for every healthy
-- peer bot across hundreds of tests produces an output payload that is too large
-- for BigQuery data transfer. Since BOCD only needs daily granularity for bots with
-- changepoints/failures, healthy peer bots can be represented by their 30-day totals.
-- The summary rows have no run_date because they cover the whole lookback window.
SELECT
  d.bot_id,
  d.test_id,
  d.variant_hash,
  b.project,
  b.builder,
  b.test_environment,
  CAST(d.run_date AS STRING) AS run_date,
  d.passes,
  d.failures,
  d.total_tasks,
  d.latest_failed_task_id,
  d.latest_failed_build_id
FROM daily_agg AS d
INNER JOIN bot_totals AS b
  USING (bot_id, test_id, variant_hash)
WHERE b.total_failures > 0

UNION ALL

SELECT
  b.bot_id,
  b.test_id,
  b.variant_hash,
  b.project,
  b.builder,
  b.test_environment,
  CAST(NULL AS STRING) AS run_date,
  b.total_passes AS passes,
  0 AS failures,
  b.total_tasks,
  NULL AS latest_failed_task_id,
  NULL AS latest_failed_build_id
FROM bot_totals AS b
WHERE b.total_failures = 0

UNION ALL

-- Step 4: Emit the daily "healthy pool": for each test, variant and day, the
-- summed runs of all healthy peer bots, with no bot_id. The runner compares each
-- bot with its peers on the same dates as the bot's stable window, so it needs
-- the healthy peers' runs per day. One row per test and day is much smaller than
-- one row per healthy bot and day.
SELECT
  CAST(NULL AS STRING) AS bot_id,
  d.test_id,
  d.variant_hash,
  ANY_VALUE(b.project) AS project,
  ANY_VALUE(b.builder) AS builder,
  ANY_VALUE(b.test_environment) AS test_environment,
  CAST(d.run_date AS STRING) AS run_date,
  SUM(d.passes) AS passes,
  0 AS failures,
  SUM(d.total_tasks) AS total_tasks,
  NULL AS latest_failed_task_id,
  NULL AS latest_failed_build_id
FROM daily_agg AS d
INNER JOIN bot_totals AS b
  USING (bot_id, test_id, variant_hash)
WHERE b.total_failures = 0
GROUP BY d.test_id, d.variant_hash, d.run_date
