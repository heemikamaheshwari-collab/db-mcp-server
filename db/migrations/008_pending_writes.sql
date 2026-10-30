-- Prepared writes waiting for the user's confirmation (two-step writes).
--
-- Stored in the database (not in server memory) so they survive restarts and work with
-- several API/MCP processes. Each belongs to the user and role that prepared it; only
-- that user can confirm it, once, before it expires. The statement is always run under
-- the user's own role, so the database re-checks every permission at confirm time.

CREATE TABLE security.pending_writes (
    token         text PRIMARY KEY,
    username      text NOT NULL,
    db_role       text NOT NULL,
    door          text NOT NULL,
    operation     text NOT NULL CHECK (operation IN ('insert', 'update', 'delete')),
    table_name    text NOT NULL,
    statement     text NOT NULL,
    params        jsonb NOT NULL,
    expected_rows integer NOT NULL,
    summary       text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    expires_at    timestamptz NOT NULL
);

-- Only the gateway itself (no SET ROLE) touches this table; app roles cannot see it.
GRANT USAGE ON SCHEMA security TO svc_gateway;
GRANT SELECT, INSERT, DELETE ON security.pending_writes TO svc_gateway;
