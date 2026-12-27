CREATE TABLE IF NOT EXISTS wecom_bindings (
    subject_hash CHAR(64) PRIMARY KEY,
    public_key CHAR(64),
    challenge_hash CHAR(64) UNIQUE,
    expires_at BIGINT,
    binding_id BIGINT,
    binding_version BIGINT,
    user_id BIGINT UNIQUE,
    account_version BIGINT,
    last_request BIGINT NOT NULL
);
