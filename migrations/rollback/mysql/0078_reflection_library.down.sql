-- Stop writers first. Retain the table when rolling back the application with data.
START TRANSACTION;
CREATE TEMPORARY TABLE reflection_guard (n INT CHECK (n=0));
INSERT INTO reflection_guard SELECT COUNT(*) FROM excellent_reflections;
DROP TEMPORARY TABLE reflection_guard;
DROP TABLE excellent_reflections;
DELETE FROM schema_migrations WHERE version='0078_reflection_library.sql';
COMMIT;
