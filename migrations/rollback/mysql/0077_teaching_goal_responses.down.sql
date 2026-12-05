-- Roll back the application while retaining this table if any responses exist.
START TRANSACTION;
CREATE TEMPORARY TABLE teaching_goal_rollback_guard (n INT CHECK (n=0));
INSERT INTO teaching_goal_rollback_guard SELECT COUNT(*) FROM teaching_goal_responses;
DROP TEMPORARY TABLE teaching_goal_rollback_guard;
DROP TABLE teaching_goal_responses;
DELETE FROM schema_migrations WHERE version='0077_teaching_goal_responses.sql';
COMMIT;
