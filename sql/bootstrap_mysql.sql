-- Run once per database, as the cluster's admin user, before using CredOPSAi.
-- For Aurora MySQL version 3 (MySQL 8.0). Version 2 has no roles and won't work.
-- This example matches `billing-dev` in metadata/databases.example.yaml. Change the
-- schema and role names to match your own.

-- 1. The account CredOPSAi logs in with. It uses IAM auth, so it has no password.
--    Create it once per cluster; skip this block for further databases.
CREATE USER 'credopsai_broker'@'%' IDENTIFIED WITH AWSAuthenticationPlugin AS 'RDS' REQUIRE SSL;
GRANT CREATE USER, PROCESS, CONNECTION_ADMIN ON *.* TO 'credopsai_broker'@'%';
-- To see which usernames exist and which ones CredOPSAi created. Leaves out password hashes.
GRANT SELECT (user, host, user_attributes) ON mysql.user TO 'credopsai_broker'@'%';

-- 2. Roles for this database. Temporary users get one of these.
CREATE ROLE 'credopsai_billing_ro'@'%', 'credopsai_billing_rw'@'%';
GRANT SELECT ON billing.* TO 'credopsai_billing_ro'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON billing.* TO 'credopsai_billing_rw'@'%';

-- 3. Let the broker hand out those roles.
GRANT 'credopsai_billing_ro'@'%', 'credopsai_billing_rw'@'%' TO 'credopsai_broker'@'%' WITH ADMIN OPTION;
