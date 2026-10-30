-- Audit: two append-only tables.
--
--   audit.changes  every row change to the shop tables, written by a trigger, so nothing
--                  can change data without leaving a record (whichever door it came from).
--   audit.events   every application call (allowed, denied or rejected), written by the
--                  shared core as svc_gateway (Phase 3).
--
-- Nobody is granted UPDATE or DELETE, and a trigger rejects them even for the owner.

CREATE TABLE audit.changes (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at         timestamptz NOT NULL DEFAULT clock_timestamp(),
    app_user   text,                    -- end user (from the door), or the login
    db_role    text NOT NULL,           -- role the change ran under, e.g. app_editor
    door       text,                    -- 'api', 'mcp', 'test', ... (app.door setting)
    table_name text NOT NULL,
    operation  text NOT NULL,           -- INSERT | UPDATE | DELETE
    row_id     integer,
    old_data   jsonb,
    new_data   jsonb,
    txid       bigint NOT NULL DEFAULT txid_current()
);
CREATE INDEX idx_changes_at ON audit.changes (at DESC);

CREATE TABLE audit.events (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at          timestamptz NOT NULL DEFAULT clock_timestamp(),
    app_user    text,
    role        text,
    door        text NOT NULL,
    tool        text NOT NULL,          -- tool / endpoint name
    arguments   jsonb NOT NULL DEFAULT '{}',
    status      text NOT NULL CHECK (status IN ('ok', 'denied', 'rejected', 'error')),
    detail      text,
    rows        integer,
    duration_ms numeric(10, 2)
);
CREATE INDEX idx_events_at ON audit.events (at DESC);

-- Row-change trigger. SECURITY DEFINER so writers need no rights on audit.changes.
-- current_user changes inside a SECURITY DEFINER function, so the caller's role is read
-- from the 'role' setting that SET ROLE maintains. password_hash is never copied.
CREATE FUNCTION audit.log_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, audit AS $$
BEGIN
    INSERT INTO audit.changes (app_user, db_role, door, table_name, operation, row_id, old_data, new_data)
    VALUES (
        security.current_app_user(),
        coalesce(nullif(current_setting('role'), 'none'), session_user::text),
        nullif(current_setting('app.door', true), ''),
        TG_TABLE_NAME,
        TG_OP,
        CASE WHEN TG_OP = 'DELETE' THEN OLD.id ELSE NEW.id END,
        CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) - 'password_hash' END,
        CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) - 'password_hash' END
    );
    RETURN NULL;   -- AFTER trigger: return value is ignored
END $$;

CREATE TRIGGER audit_changes AFTER INSERT OR UPDATE OR DELETE ON private.customers
    FOR EACH ROW EXECUTE FUNCTION audit.log_change();
CREATE TRIGGER audit_changes AFTER INSERT OR UPDATE OR DELETE ON private.products
    FOR EACH ROW EXECUTE FUNCTION audit.log_change();
CREATE TRIGGER audit_changes AFTER INSERT OR UPDATE OR DELETE ON private.orders
    FOR EACH ROW EXECUTE FUNCTION audit.log_change();
CREATE TRIGGER audit_changes AFTER INSERT OR UPDATE OR DELETE ON private.order_items
    FOR EACH ROW EXECUTE FUNCTION audit.log_change();

-- Append-only, even for the table owner.
CREATE FUNCTION audit.reject_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit log is append-only: % is not allowed on %', TG_OP, TG_TABLE_NAME
          USING ERRCODE = 'insufficient_privilege';
END $$;

CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON audit.changes
    FOR EACH ROW EXECUTE FUNCTION audit.reject_change();
CREATE TRIGGER append_only_truncate BEFORE TRUNCATE ON audit.changes
    FOR EACH STATEMENT EXECUTE FUNCTION audit.reject_change();
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON audit.events
    FOR EACH ROW EXECUTE FUNCTION audit.reject_change();
CREATE TRIGGER append_only_truncate BEFORE TRUNCATE ON audit.events
    FOR EACH STATEMENT EXECUTE FUNCTION audit.reject_change();

-- The core logs application calls as svc_gateway itself (no SET ROLE): insert only.
GRANT USAGE ON SCHEMA audit TO svc_gateway;
GRANT INSERT ON audit.events TO svc_gateway;

-- Read access for roles with `audit: true` goes through these views (R__grants.sql).
GRANT USAGE ON SCHEMA audit TO app_view_owner;
GRANT SELECT ON audit.changes, audit.events TO app_view_owner;

CREATE VIEW app.audit_events  WITH (security_barrier = true) AS SELECT * FROM audit.events;
CREATE VIEW app.audit_changes WITH (security_barrier = true) AS SELECT * FROM audit.changes;
ALTER VIEW app.audit_events  OWNER TO app_view_owner;
ALTER VIEW app.audit_changes OWNER TO app_view_owner;

REVOKE ALL ON FUNCTION audit.log_change(), audit.reject_change() FROM PUBLIC;
