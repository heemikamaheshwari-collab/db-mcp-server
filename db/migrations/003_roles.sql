-- Database roles. Roles are cluster-wide, so creation is idempotent (the test database
-- shares them with 'shop').
--
--   app_viewer, app_editor, app_regional, app_admin
--       NOLOGIN roles that carry the permissions from policy/policy.yaml (R__grants.sql).
--   app_view_owner
--       owns the app.* views. Views read the private tables with its rights, while
--       row-level security still sees the real caller (current_user).
--   svc_gateway
--       the only login used by both doors (API and MCP). It has NO rights of its own:
--       memberships are INHERIT FALSE, so it must `SET LOCAL ROLE app_x` per transaction.
--       Its password is set by scripts/migrate.py from DB_GATEWAY_PASSWORD.

DO $$
DECLARE r text;
BEGIN
    FOREACH r IN ARRAY ARRAY['app_viewer', 'app_editor', 'app_regional', 'app_admin', 'app_view_owner'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN NOINHERIT', r);
        END IF;
    END LOOP;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'svc_gateway') THEN
        CREATE ROLE svc_gateway LOGIN NOINHERIT;
    END IF;
END $$;

GRANT app_viewer, app_editor, app_regional, app_admin TO svc_gateway WITH INHERIT FALSE, SET TRUE;

-- Unqualified table names resolve to the safe views (SELECT * FROM orders -> app.orders).
ALTER ROLE svc_gateway SET search_path = app;
