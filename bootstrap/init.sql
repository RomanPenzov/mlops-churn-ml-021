-- Инициализация стенда. Запускает сервис db-init (bootstrap/init.sh) под суперпользователем.
-- Скрипт идемпотентный: повторный запуск не дублирует данные и не трогает схему student.
\set ON_ERROR_STOP on
\set QUIET on
SET client_min_messages = warning;

-- 1. Роли. Пароли приходят из .env через psql -v; ALTER синхронизирует их при смене .env.
SELECT format('CREATE ROLE %I LOGIN', r) FROM unnest(ARRAY['student', 'mlflow', 'model_api']) r
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) \gexec
ALTER ROLE student PASSWORD :'student_password';
ALTER ROLE mlflow PASSWORD :'mlflow_db_password';
ALTER ROLE model_api PASSWORD :'model_api_password';

-- 2. Служебная база MLflow — отдельная база и владелец в том же PostgreSQL.
SELECT 'CREATE DATABASE mlflow OWNER mlflow'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'mlflow') \gexec
REVOKE ALL ON DATABASE mlflow FROM PUBLIC;
GRANT ALL ON DATABASE mlflow TO mlflow;
REVOKE ALL ON DATABASE ml FROM PUBLIC;
GRANT CONNECT ON DATABASE ml TO student, model_api;

\connect ml
SET client_min_messages = warning;
ALTER DATABASE ml SET timezone TO 'UTC';
ALTER ROLE student IN DATABASE ml SET search_path = student, source_v1;

-- 3. Источник source_v1: только чтение для ученика.
CREATE SCHEMA IF NOT EXISTS source_v1;
COMMENT ON SCHEMA source_v1 IS 'Учебные данные онлайн-кинотеатра с подпиской, версия v1. Только чтение.';

CREATE TABLE IF NOT EXISTS source_v1.users (
    user_id        integer PRIMARY KEY,
    signup_at      timestamptz NOT NULL,
    city           text NOT NULL,
    age            integer CHECK (age BETWEEN 14 AND 100),
    channel        text NOT NULL CHECK (channel IN ('organic', 'ads', 'referral', 'partner')),
    payment_method text NOT NULL CHECK (payment_method IN ('card', 'sbp', 'gift_card'))
);
CREATE TABLE IF NOT EXISTS source_v1.events (
    event_id      integer PRIMARY KEY,
    user_id       integer NOT NULL REFERENCES source_v1.users,
    event_time    timestamptz NOT NULL,
    event_name    text NOT NULL CHECK (event_name IN ('watch', 'support_ticket')),
    watch_minutes integer CHECK (watch_minutes > 0)
);
CREATE TABLE IF NOT EXISTS source_v1.payments (
    payment_id integer PRIMARY KEY,
    user_id    integer NOT NULL REFERENCES source_v1.users,
    paid_at    timestamptz NOT NULL,
    plan       text NOT NULL CHECK (plan IN ('basic', 'standard', 'premium')),
    amount     numeric(10, 2) NOT NULL CHECK (amount > 0),
    status     text NOT NULL CHECK (status IN ('success', 'failed'))
);
CREATE INDEX IF NOT EXISTS events_user_time ON source_v1.events (user_id, event_time);
CREATE INDEX IF NOT EXISTS payments_user_time ON source_v1.payments (user_id, paid_at);
CREATE TABLE IF NOT EXISTS source_v1.dataset_release (
    dataset_version text PRIMARY KEY,
    seed            integer NOT NULL,
    loaded_at       timestamptz NOT NULL DEFAULT now()
);

COMMENT ON TABLE source_v1.users IS 'Пользователи. Одна строка = пользователь.';
COMMENT ON COLUMN source_v1.users.signup_at IS 'Момент регистрации и первой оплаты, UTC. Может быть раньше начала данных (2026-06-01)';
COMMENT ON COLUMN source_v1.users.age IS 'Возраст из анкеты; пусто, если не указан';
COMMENT ON COLUMN source_v1.users.channel IS 'Откуда пришёл: organic, ads, referral, partner';
COMMENT ON COLUMN source_v1.users.payment_method IS 'Способ оплаты: card, sbp, gift_card';
COMMENT ON TABLE source_v1.events IS 'События приложения с 2026-06-01. watch — просмотр, support_ticket — обращение в поддержку.';
COMMENT ON COLUMN source_v1.events.event_time IS 'Момент события, UTC';
COMMENT ON COLUMN source_v1.events.watch_minutes IS 'Минут просмотра; только у событий watch';
COMMENT ON TABLE source_v1.payments IS 'Списания за подписку с 2026-06-01. Раз в месяц; неудачное списание повторяется на следующий день.';
COMMENT ON COLUMN source_v1.payments.paid_at IS 'Момент попытки списания, UTC';
COMMENT ON COLUMN source_v1.payments.plan IS 'Тариф, за который списание: basic, standard, premium';
COMMENT ON COLUMN source_v1.payments.status IS 'success — оплачено, failed — списание не прошло';

-- 4. Загрузка версии v1 одной транзакцией. Если версия уже загружена — пропуск.
\set manifest `cat /data/manifest.json`
BEGIN;
SELECT NOT EXISTS (SELECT 1 FROM source_v1.dataset_release WHERE dataset_version = 'v1') AS need_load \gset
\if :need_load
\echo 'Загружаю данные v1…'
TRUNCATE source_v1.events, source_v1.payments, source_v1.users;
\copy source_v1.users FROM '/data/v1/users.csv' WITH (FORMAT csv, HEADER true)
\copy source_v1.events FROM '/data/v1/events.csv' WITH (FORMAT csv, HEADER true)
\copy source_v1.payments FROM '/data/v1/payments.csv' WITH (FORMAT csv, HEADER true)
INSERT INTO source_v1.dataset_release (dataset_version, seed)
VALUES ('v1', ((:'manifest')::jsonb ->> 'seed')::int);
\else
\echo 'Данные v1 уже загружены — пропускаю загрузку.'
\endif
COMMIT;
ANALYZE source_v1.users, source_v1.events, source_v1.payments;

GRANT USAGE ON SCHEMA source_v1 TO student;
GRANT SELECT ON ALL TABLES IN SCHEMA source_v1 TO student;

-- 5. Личная схема ученика: витрина признаков и всё своё — здесь.
--    Сервис модели читает только её (и только чтение).
CREATE SCHEMA IF NOT EXISTS student AUTHORIZATION student;
COMMENT ON SCHEMA student IS 'Личная схема ученика: витрина признаков и прочее. Сброс — см. README.';
GRANT USAGE ON SCHEMA student TO model_api;
GRANT SELECT ON ALL TABLES IN SCHEMA student TO model_api;
ALTER DEFAULT PRIVILEGES FOR ROLE student IN SCHEMA student GRANT SELECT ON TABLES TO model_api;

-- 6. Проверки: число строк = manifest, число активных подписчиков на каждый срез = manifest.
--    Активный на срез — была успешная оплата в предыдущем календарном месяце.
--    Ключи и ссылки проверяют PRIMARY KEY / REFERENCES при загрузке.
CREATE TEMP TABLE check_result AS
SELECT 'rows ' || t.key AS check_name,
       (t.value ->> 'rows')::bigint AS expected,
       CASE t.key
           WHEN 'users' THEN (SELECT count(*) FROM source_v1.users)
           WHEN 'events' THEN (SELECT count(*) FROM source_v1.events)
           WHEN 'payments' THEN (SELECT count(*) FROM source_v1.payments)
       END AS actual
FROM jsonb_each((:'manifest')::jsonb -> 'tables') t
UNION ALL
SELECT 'active users ' || (c ->> 'cutoff_date'), (c ->> 'active_users')::bigint,
       (SELECT count(DISTINCT p.user_id) FROM source_v1.payments p
        WHERE p.status = 'success'
          AND p.paid_at >= (c ->> 'cutoff_date')::date - interval '1 month'
          AND p.paid_at < (c ->> 'cutoff_date')::date)
FROM jsonb_array_elements((:'manifest')::jsonb -> 'cutoffs') c;

SELECT check_name, expected, actual, CASE WHEN expected = actual THEN 'OK' ELSE 'FAIL' END AS status
FROM check_result ORDER BY check_name;

SELECT count(*) = 0 AS all_ok FROM check_result WHERE expected IS DISTINCT FROM actual \gset
\if :all_ok
\echo 'Проверки пройдены: стенд готов.'
\else
DO $$ BEGIN RAISE EXCEPTION 'Данные не совпадают с data/manifest.json. Пересоздайте стенд: docker compose down -v, затем docker compose up -d'; END $$;
\endif
