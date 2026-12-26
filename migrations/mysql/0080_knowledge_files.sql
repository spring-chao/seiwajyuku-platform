CREATE TABLE IF NOT EXISTS knowledge_files (
    file_id VARCHAR(32) PRIMARY KEY,
    digest CHAR(64) NOT NULL UNIQUE,
    author_id BIGINT NOT NULL,
    filename VARCHAR(128) NOT NULL,
    category VARCHAR(32) NOT NULL,
    original MEDIUMBLOB NOT NULL,
    byte_size INTEGER NOT NULL,
    entry_ids TEXT NOT NULL,
    note VARCHAR(200) NOT NULL,
    share_status VARCHAR(16) NOT NULL DEFAULT 'private',
    share_revision INTEGER NOT NULL DEFAULT 0,
    class_org_unit_id VARCHAR(128),
    study_year INTEGER,
    study_month INTEGER,
    meeting VARCHAR(20),
    material VARCHAR(20),
    created_at VARCHAR(40) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
