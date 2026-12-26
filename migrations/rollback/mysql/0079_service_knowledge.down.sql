-- Stop writers. Abort on the first error and retain populated tables.
START TRANSACTION;
CREATE TEMPORARY TABLE knowledge_guard (n INT CHECK (n=0));
INSERT INTO knowledge_guard SELECT
 (SELECT COUNT(*) FROM knowledge_entries WHERE entry_id <> '_lock') +
 (SELECT COUNT(*) FROM knowledge_feedback);
DROP TEMPORARY TABLE knowledge_guard;
DROP TABLE knowledge_feedback;
DROP TABLE knowledge_entries;
DELETE FROM schema_migrations WHERE version='0079_service_knowledge.sql';
COMMIT;
