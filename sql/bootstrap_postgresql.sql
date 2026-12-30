-- Run once per database, as the cluster's master user, before using CredOPSAi.
-- This example matches `orders-dev` in policy.example.yaml. Change the database,
-- schema and role names to match your own policy.yaml.

-- 1. The account CredOPSAi logs in with. It uses IAM auth, so it has no password.
--    Create it once per cluster; skip this block for further databases.
CREATE ROLE credopsai_broker LOGIN CREATEROLE;
GRANT rds_iam TO credopsai_broker;
GRANT pg_signal_backend TO credopsai_broker;  -- to end sessions at expiry

-- 2. Group roles for this database. Temporary logins inherit from one of these.
CREATE ROLE credopsai_orders_ro NOLOGIN;
CREATE ROLE credopsai_orders_rw NOLOGIN;

GRANT CONNECT ON DATABASE orders TO credopsai_orders_ro, credopsai_orders_rw;
GRANT USAGE ON SCHEMA public TO credopsai_orders_ro, credopsai_orders_rw;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO credopsai_orders_ro;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO credopsai_orders_rw;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO credopsai_orders_rw;

-- Cover future tables too. This applies only to tables created by the role that
-- runs it, so repeat it with FOR ROLE <owner> for each role that owns tables.
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO credopsai_orders_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO credopsai_orders_rw;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE ON SEQUENCES TO credopsai_orders_rw;

-- 3. Let the broker hand out membership of the group roles.
GRANT credopsai_orders_ro, credopsai_orders_rw TO credopsai_broker WITH ADMIN OPTION;

-- 4. PostgreSQL 14 and earlier let every user create tables in `public`. A login
--    that owns a table can't be dropped, so turn that off. Check first that no
--    application relies on it.
-- REVOKE CREATE ON SCHEMA public FROM PUBLIC;
