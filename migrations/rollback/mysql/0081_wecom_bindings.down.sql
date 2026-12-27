-- Stop writers. Do not drop registered trust or binding records.
START TRANSACTION;
CREATE TEMPORARY TABLE wecom_guard (n INT CHECK (n=0));
INSERT INTO wecom_guard SELECT COUNT(*) FROM wecom_bindings;
DROP TEMPORARY TABLE wecom_guard;
DROP TABLE wecom_bindings;
DELETE FROM schema_migrations WHERE version='0081_wecom_bindings.sql';
COMMIT;
