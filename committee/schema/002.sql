CREATE TABLE tasks (
    id TEXT PRIMARY KEY, parent_id TEXT REFERENCES tasks(id), parent_version INTEGER,
    depth INTEGER NOT NULL, creator TEXT NOT NULL,
    assignee TEXT NOT NULL REFERENCES members(id), reviewer TEXT NOT NULL REFERENCES members(id),
    title TEXT NOT NULL, instruction TEXT NOT NULL, acceptance TEXT NOT NULL,
    version INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN
        ('pending','running','blocked','review','completed','cancelled')),
    reason TEXT, blocker TEXT, wait_for TEXT REFERENCES tasks(id),
    reworks INTEGER NOT NULL DEFAULT 0, budget INTEGER NOT NULL, deadline REAL,
    accepted_generation INTEGER, accepted_epoch INTEGER,
    created_at REAL NOT NULL, updated_at REAL NOT NULL,
    CHECK(assignee<>reviewer)
);
CREATE INDEX task_parent ON tasks(parent_id);
CREATE INDEX due_tasks ON tasks(deadline);
CREATE TABLE versions (
    task_id TEXT NOT NULL REFERENCES tasks(id), version INTEGER NOT NULL,
    assignee TEXT NOT NULL, reviewer TEXT NOT NULL, title TEXT NOT NULL,
    instruction TEXT NOT NULL, acceptance TEXT NOT NULL, changed_at REAL NOT NULL, reason TEXT NOT NULL,
    PRIMARY KEY(task_id,version)
);
CREATE TABLE results (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL, version INTEGER NOT NULL, author TEXT NOT NULL,
    summary TEXT NOT NULL, artifacts TEXT NOT NULL, evidence TEXT NOT NULL,
    submitted REAL NOT NULL, UNIQUE(task_id,version),
    FOREIGN KEY(task_id,version) REFERENCES versions(task_id,version)
);
CREATE TABLE reviews (
    id TEXT PRIMARY KEY, result_id TEXT NOT NULL UNIQUE REFERENCES results(id),
    author TEXT NOT NULL, verdict TEXT NOT NULL, comment TEXT NOT NULL, reviewed REAL NOT NULL
);
CREATE TABLE jobs (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL, version INTEGER NOT NULL,
    owner TEXT NOT NULL, ref TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN
        ('new','running','ended','unknown')), updated_at REAL NOT NULL,
    FOREIGN KEY(task_id,version) REFERENCES versions(task_id,version)
);
CREATE TABLE controls (
    agent_id TEXT NOT NULL REFERENCES members(id), epoch INTEGER NOT NULL, actor TEXT NOT NULL,
    action TEXT NOT NULL, changed_at REAL NOT NULL, PRIMARY KEY(agent_id,epoch)
);
CREATE INDEX task_mail ON messages(task_id,version);
