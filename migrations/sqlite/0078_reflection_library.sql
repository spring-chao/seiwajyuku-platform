CREATE TABLE IF NOT EXISTS excellent_reflections (
    id INTEGER PRIMARY KEY,
    class_id VARCHAR(64) NOT NULL,
    shared_on VARCHAR(10) NOT NULL,
    revisit_on VARCHAR(10) NOT NULL,
    author VARCHAR(80) NOT NULL,
    title VARCHAR(200) NOT NULL,
    body TEXT NOT NULL,
    revisit_text TEXT NOT NULL,
    fingerprint CHAR(64) NOT NULL UNIQUE,
    revision INTEGER NOT NULL DEFAULT 1,
    updated_at DATETIME NOT NULL,
    FOREIGN KEY (class_id) REFERENCES org_units(id)
);
CREATE INDEX IF NOT EXISTS ix_reflections_shared ON excellent_reflections(class_id, shared_on);
CREATE INDEX IF NOT EXISTS ix_reflections_revisit ON excellent_reflections(class_id, revisit_on);
