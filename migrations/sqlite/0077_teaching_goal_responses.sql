CREATE TABLE IF NOT EXISTS teaching_goal_responses (
    binding_id INTEGER NOT NULL REFERENCES class_learning_bindings(id),
    member_id INTEGER NOT NULL REFERENCES members(id),
    goal_code TEXT NOT NULL,
    achieved INTEGER NULL CHECK (achieved IN (0, 1)),
    deferred_month TEXT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (binding_id, member_id, goal_code)
);
