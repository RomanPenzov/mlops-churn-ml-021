
-- ============================================================
-- ML-021: Customer Churn Prediction
-- Feature table: student.churn_features
--
-- Grain: one active subscriber per cutoff date.
-- All temporal boundaries are defined in UTC.
-- Feature windows are half-open: [start, end).
-- ============================================================

BEGIN;

SET LOCAL TIME ZONE 'UTC';

DROP TABLE IF EXISTS student.churn_features;

CREATE TABLE student.churn_features AS

WITH

-- 1. Define prediction cutoff dates.

cutoffs AS (
    SELECT
        cutoff_date,
        cutoff_date::timestamptz AS cutoff_at
    FROM (
        VALUES
            (DATE '2026-09-01'),
            (DATE '2026-10-01'),
            (DATE '2026-11-01'),
            (DATE '2026-12-01')
    ) AS dates(cutoff_date)
),

-- 2. Identify active subscribers.
-- An active subscriber has a successful payment
-- in the previous calendar month.

active_subscribers AS (
    SELECT DISTINCT
        p.user_id,
        c.cutoff_date,
        c.cutoff_at
    FROM cutoffs AS c
    JOIN source_v1.payments AS p
        ON p.paid_at >= c.cutoff_at - INTERVAL '1 month'
        AND p.paid_at < c.cutoff_at
        AND p.status = 'success'
),

-- 3. Calculate customer tenure.

user_features AS (
    SELECT
        a.user_id,
        a.cutoff_date,
        a.cutoff_at,

        a.cutoff_date
            - (u.signup_at AT TIME ZONE 'UTC')::date
            AS tenure_days

    FROM active_subscribers AS a
    JOIN source_v1.users AS u
        ON a.user_id = u.user_id
),

-- 4. Calculate payment-related features.

payment_features AS (
    SELECT
        a.user_id,
        a.cutoff_date,

        (
            SELECT p.plan
            FROM source_v1.payments AS p
            WHERE p.user_id = a.user_id
                AND p.status = 'success'
                AND p.paid_at < a.cutoff_at
            ORDER BY p.paid_at DESC
            LIMIT 1
        ) AS plan,

        COUNT(p.user_id) FILTER (
            WHERE p.status = 'failed'
                AND p.paid_at >=
                    a.cutoff_at - INTERVAL '90 days'
        ) AS payment_failures_90d

    FROM active_subscribers AS a

    LEFT JOIN source_v1.payments AS p
        ON p.user_id = a.user_id
        AND p.paid_at < a.cutoff_at
        AND p.paid_at >=
            a.cutoff_at - INTERVAL '90 days'

    GROUP BY
        a.user_id,
        a.cutoff_date,
        a.cutoff_at
),

-- 5. Calculate behavioral features.
-- Only events strictly before the cutoff are allowed.

event_features AS (
    SELECT
        a.user_id,
        a.cutoff_date,

        COUNT(e.user_id) FILTER (
            WHERE e.event_name = 'watch'
                AND e.event_time >=
                    a.cutoff_at - INTERVAL '30 days'
        ) AS watch_sessions_30d,

        COALESCE(
            SUM(e.watch_minutes) FILTER (
                WHERE e.event_name = 'watch'
                    AND e.event_time >=
                        a.cutoff_at - INTERVAL '30 days'
            ),
            0
        ) AS watch_minutes_30d,

        COALESCE(
            SUM(e.watch_minutes) FILTER (
                WHERE e.event_name = 'watch'
                    AND e.event_time >=
                        a.cutoff_at - INTERVAL '60 days'
                    AND e.event_time <
                        a.cutoff_at - INTERVAL '30 days'
            ),
            0
        ) AS watch_minutes_prev_30d,

        FLOOR(
            EXTRACT(
                EPOCH FROM (
                    a.cutoff_at
                    - MAX(e.event_time) FILTER (
                        WHERE e.event_name = 'watch'
                    )
                )
            ) / 86400
        )::integer AS days_since_last_watch,

        COUNT(e.user_id) FILTER (
            WHERE e.event_name = 'support_ticket'
                AND e.event_time >=
                    a.cutoff_at - INTERVAL '90 days'
        ) AS support_tickets_90d

    FROM active_subscribers AS a

    LEFT JOIN source_v1.events AS e
        ON e.user_id = a.user_id
        AND e.event_time < a.cutoff_at

    GROUP BY
        a.user_id,
        a.cutoff_date,
        a.cutoff_at
),

-- 6. Calculate the target independently.
-- Future payments are used ONLY for the target.
-- The December target is unknown.

targets AS (
    SELECT
        a.user_id,
        a.cutoff_date,

        CASE
            WHEN a.cutoff_date = DATE '2026-12-01'
                THEN NULL::boolean

            ELSE NOT EXISTS (
                SELECT 1
                FROM source_v1.payments AS p
                WHERE p.user_id = a.user_id
                    AND p.status = 'success'
                    AND p.paid_at >= a.cutoff_at
                    AND p.paid_at <
                        a.cutoff_at + INTERVAL '1 month'
            )
        END AS churned

    FROM active_subscribers AS a
)

-- 7. Assemble the final feature table.

SELECT
    u.user_id,
    u.cutoff_date,
    t.churned,
    u.tenure_days,
    p.plan,
    e.watch_sessions_30d,
    e.watch_minutes_30d,
    e.watch_minutes_prev_30d,
    e.days_since_last_watch,
    e.support_tickets_90d,
    p.payment_failures_90d

FROM user_features AS u

JOIN payment_features AS p
    ON u.user_id = p.user_id
    AND u.cutoff_date = p.cutoff_date

JOIN event_features AS e
    ON u.user_id = e.user_id
    AND u.cutoff_date = e.cutoff_date

JOIN targets AS t
    ON u.user_id = t.user_id
    AND u.cutoff_date = t.cutoff_date;

-- 8. Enforce the uniqueness of each subscriber-cutoff pair.

ALTER TABLE student.churn_features
    ADD PRIMARY KEY (user_id, cutoff_date);

COMMIT;
