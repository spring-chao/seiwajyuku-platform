CREATE TABLE IF NOT EXISTS teaching_goal_responses (
    binding_id BIGINT NOT NULL,
    member_id BIGINT NOT NULL,
    goal_code VARCHAR(64) NOT NULL,
    achieved TINYINT NULL CHECK (achieved IN (0, 1)),
    deferred_month CHAR(7) NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (binding_id, member_id, goal_code),
    FOREIGN KEY (binding_id) REFERENCES class_learning_bindings(id),
    FOREIGN KEY (member_id) REFERENCES members(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
