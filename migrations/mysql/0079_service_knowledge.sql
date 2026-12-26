CREATE TABLE IF NOT EXISTS knowledge_entries (
    entry_id VARCHAR(48) PRIMARY KEY,
    revision INTEGER NOT NULL,
    live_json TEXT,
    draft_json TEXT,
    status VARCHAR(16) NOT NULL,
    author_id BIGINT NOT NULL,
    reason VARCHAR(200) NOT NULL,
    updated_at VARCHAR(40) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS knowledge_feedback (
    feedback_id VARCHAR(32) PRIMARY KEY,
    channel VARCHAR(16) NOT NULL,
    question VARCHAR(120) NOT NULL,
    created_at VARCHAR(40) NOT NULL,
    resolved_by BIGINT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
INSERT IGNORE INTO knowledge_entries
(entry_id,revision,status,author_id,reason,updated_at) VALUES ('_lock',0,'LOCK',0,'','');
