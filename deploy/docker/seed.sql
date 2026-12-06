-- Seed warehouse for the Veristack 2.0 governance demo.
-- Everything here is generated with generate_series, so the fixture is
-- reproducible and contains no real customer data.

CREATE SCHEMA IF NOT EXISTS analytics;

-- 1. Dirty table: a duplicated key plus four columns that are NULL for every
--    row. Measured with the reference policy it scans at 78.6 (four HIGH, eight
--    MEDIUM findings, completeness 63.9)
--    findings; raise `min_quality_score` to 80 and it is refused. The 60-second
--    console demo uses CSV fixtures that score below 70 so the hard block is
--    visible without changing policy.
CREATE TABLE analytics.orders_dirty AS
SELECT
    1                                                   AS order_id,
    NULL::text                                          AS amount_text,
    NULL::numeric                                       AS amount,
    NULL::text                                          AS region,
    NULL::text                                          AS site,
    'x'::text                                           AS tag
FROM generate_series(1, 400) AS s(i);

-- 1b. Confounding table expressed as a spreadsheet-formula column, so a scan of
--     the warehouse also exercises the string-format detector.
CREATE TABLE analytics.orders_formula AS
SELECT
    1                                                   AS order_id,
    '=cmd|'' /C calc''!A0'::text                        AS amount,
    ''::text                                            AS region,
    ''::text                                            AS site
FROM generate_series(1, 400) AS s(i);

-- 2. Confounded table: site drives both treatment (discount) and outcome
--    (converted). A marginal association is visible; adjusting for site is not.
CREATE TABLE analytics.orders_confounded AS
SELECT
    i                                                   AS order_id,
    CASE WHEN i % 5 < 4 THEN 1 ELSE 0 END                AS discount,
    CASE WHEN i % 5 < 4 THEN 1 ELSE 0 END                AS converted,
    CASE WHEN i % 5 < 4 THEN 'north' ELSE 'south' END    AS site,
    (10 + (i % 97) * 0.5)::numeric(10, 2)                AS amount,
    CASE WHEN i % 2 = 0 THEN 'A' ELSE 'B' END            AS region
FROM generate_series(1, 700) AS s(i);

-- 3. Clean-ish table: no sentinel values, unique keys, balanced categories.
CREATE TABLE analytics.orders AS
SELECT
    i                                                   AS order_id,
    (20 + (i * 37 % 480))::numeric(10, 2)                AS amount,
    CASE WHEN i % 3 = 0 THEN 'A' ELSE 'B' END            AS region,
    CASE WHEN i % 2 = 0 THEN 'north' ELSE 'south' END    AS site,
    CASE WHEN i % 2 = 0 THEN 1 ELSE 0 END                AS discount,
    CASE WHEN i % 7 = 0 THEN 1 ELSE 0 END                AS converted
FROM generate_series(1, 600) AS s(i);

CREATE INDEX IF NOT EXISTS orders_order_id_idx ON analytics.orders (order_id);

-- A read-only role is enough for scanning; the gateway never writes here.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'veristack_ro') THEN
        CREATE ROLE veristack_ro LOGIN PASSWORD 'veristack_ro';
    END IF;
END
$$;
GRANT USAGE ON SCHEMA analytics TO veristack_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO veristack_ro;
-- Tables created later (e.g. by a dbt run) stay readable by the scanner role.
ALTER DEFAULT PRIVILEGES IN SCHEMA analytics GRANT SELECT ON TABLES TO veristack_ro;
