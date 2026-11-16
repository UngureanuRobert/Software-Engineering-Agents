-- Software Engineering Agents control-plane schema. Temporal keeps the execution history; these tables are the queryable projection
-- (tasks, events, snapshots), the claim-check stores (transcripts) and the audit trail (tool and model calls).

CREATE TABLE IF NOT EXISTS repositories (
    name          text PRIMARY KEY,
    source        text NOT NULL,
    head          text,
    registered_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS tasks (
    task_id          text PRIMARY KEY,
    repo             text NOT NULL,
    base_ref         text NOT NULL DEFAULT 'main',
    title            text NOT NULL DEFAULT '',
    issue            text NOT NULL,
    mode             text NOT NULL,
    status           text NOT NULL DEFAULT 'created',
    phase            text,
    outcome          text,
    outcome_reason   text,
    base_sha         text,
    head             text,
    branch           text,
    delivered_commit text,
    workflow_id      text,
    usage            jsonb NOT NULL DEFAULT '{}'::jsonb,
    spec             jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_by       text NOT NULL DEFAULT '',
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    finished_at      timestamptz
);
CREATE INDEX IF NOT EXISTS tasks_status_idx ON tasks (status, created_at DESC);
CREATE INDEX IF NOT EXISTS tasks_repo_idx ON tasks (repo, created_at DESC);

CREATE TABLE IF NOT EXISTS task_events (
    task_id text NOT NULL REFERENCES tasks (task_id) ON DELETE CASCADE,
    seq     integer NOT NULL,
    ts      timestamptz NOT NULL,
    type    text NOT NULL,
    actor   text NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (task_id, seq)
);

CREATE TABLE IF NOT EXISTS task_snapshots (
    task_id    text PRIMARY KEY REFERENCES tasks (task_id) ON DELETE CASCADE,
    seq        integer NOT NULL,
    state      jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS approvals (
    task_id      text NOT NULL REFERENCES tasks (task_id) ON DELETE CASCADE,
    approval_id  text NOT NULL,
    kind         text NOT NULL,
    subject      text NOT NULL DEFAULT '',
    details      text NOT NULL DEFAULT '',
    status       text NOT NULL,
    requested_at timestamptz,
    decided_at   timestamptz,
    decided_by   text NOT NULL DEFAULT '',
    reason       text NOT NULL DEFAULT '',
    PRIMARY KEY (task_id, approval_id)
);
CREATE INDEX IF NOT EXISTS approvals_pending_idx ON approvals (status) WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS transcripts (
    transcript_id text NOT NULL,
    seq           integer NOT NULL,
    message       jsonb NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (transcript_id, seq)
);

CREATE TABLE IF NOT EXISTS tool_calls (
    id         bigserial PRIMARY KEY,
    task_id    text NOT NULL,
    node_id    text NOT NULL,
    agent      text NOT NULL,
    seq        integer NOT NULL,
    tool       text NOT NULL,
    arguments  jsonb NOT NULL DEFAULT '{}'::jsonb,
    ok         boolean NOT NULL,
    denied     boolean NOT NULL DEFAULT false,
    tree_in    text,
    tree_out   text,
    duration_s double precision,
    summary    text,
    ts         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (task_id, node_id, seq)
);
CREATE INDEX IF NOT EXISTS tool_calls_task_idx ON tool_calls (task_id, node_id, seq);

CREATE TABLE IF NOT EXISTS llm_calls (
    id                 bigserial PRIMARY KEY,
    task_id            text NOT NULL,
    node_id            text NOT NULL,
    agent              text NOT NULL,
    seq                integer NOT NULL,
    provider           text,
    model              text,
    input_tokens       integer NOT NULL DEFAULT 0,
    output_tokens      integer NOT NULL DEFAULT 0,
    cache_read_tokens  integer NOT NULL DEFAULT 0,
    cache_write_tokens integer NOT NULL DEFAULT 0,
    cost_usd           double precision NOT NULL DEFAULT 0,
    latency_s          double precision,
    tool_calls         jsonb NOT NULL DEFAULT '[]'::jsonb,
    notes              jsonb NOT NULL DEFAULT '[]'::jsonb,
    ts                 timestamptz NOT NULL DEFAULT now(),
    UNIQUE (task_id, node_id, seq)
);
CREATE INDEX IF NOT EXISTS llm_calls_task_idx ON llm_calls (task_id, node_id, seq);

CREATE TABLE IF NOT EXISTS benchmark_runs (
    run_id      text PRIMARY KEY,
    config      jsonb NOT NULL,
    summary     jsonb NOT NULL DEFAULT '{}'::jsonb,
    results     jsonb NOT NULL DEFAULT '[]'::jsonb,
    status      text NOT NULL DEFAULT 'running',
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);
