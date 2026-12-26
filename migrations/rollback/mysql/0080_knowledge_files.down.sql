-- Stop writers. Refuse to drop archived originals.
START TRANSACTION;
CREATE TEMPORARY TABLE knowledge_files_guard (n INT CHECK (n=0));
INSERT INTO knowledge_files_guard SELECT COUNT(*) FROM knowledge_files;
DROP TEMPORARY TABLE knowledge_files_guard;
DROP TABLE knowledge_files;
DELETE FROM schema_migrations WHERE version='0080_knowledge_files.sql';
COMMIT;
