CREATE TABLE IF NOT EXISTS excellent_reflections (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    class_id VARCHAR(64) NOT NULL,
    shared_on VARCHAR(10) NOT NULL,
    revisit_on VARCHAR(10) NOT NULL,
    author VARCHAR(80) NOT NULL,
    title VARCHAR(200) NOT NULL,
    body MEDIUMTEXT NOT NULL,
    revisit_text TEXT NOT NULL,
    fingerprint CHAR(64) NOT NULL UNIQUE,
    revision INTEGER NOT NULL DEFAULT 1,
    updated_at DATETIME NOT NULL,
    FOREIGN KEY (class_id) REFERENCES org_units(id),
    INDEX ix_reflections_shared (class_id, shared_on),
    INDEX ix_reflections_revisit (class_id, revisit_on)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
