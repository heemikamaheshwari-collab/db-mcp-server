-- Security helpers: who is asking, masking, and the user -> region scope.

-- Which regions each regional manager may see. Filled by scripts/seed_pg.py for demo users.
CREATE TABLE security.user_scope (
    username text NOT NULL,
    region   text NOT NULL CHECK (region IN ('North', 'South', 'East', 'West')),
    PRIMARY KEY (username, region)
);

-- The end user behind this request. Only svc_gateway (the API/MCP doors) may name a user
-- via the transaction setting app.user; any other login is simply itself.
CREATE FUNCTION security.current_app_user() RETURNS text
LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN session_user = 'svc_gateway'
                THEN nullif(current_setting('app.user', true), '')
                ELSE session_user::text END
$$;

-- Same masking as v1: r****@gmail.com, 98******10, ****
CREATE FUNCTION security.mask(value text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE
        WHEN value IS NULL          THEN NULL
        WHEN position('@' IN value) > 0
             THEN left(value, 1) || '****@' || split_part(value, '@', 2)
        WHEN length(value) <= 4     THEN repeat('*', length(value))
        ELSE left(value, 2) || repeat('*', length(value) - 4) || right(value, 2)
    END
$$;

-- Does the current role see real values of masked columns? ('USAGE' = has the role's
-- privileges, so svc_gateway itself, whose memberships do not inherit, never qualifies.)
CREATE FUNCTION security.is_unmasked() RETURNS boolean
LANGUAGE sql STABLE AS $$ SELECT pg_has_role(current_user, 'app_admin', 'USAGE') $$;

-- Is the current role limited to its regions?
CREATE FUNCTION security.is_row_scoped() RETURNS boolean
LANGUAGE sql STABLE AS $$ SELECT pg_has_role(current_user, 'app_regional', 'USAGE') $$;

-- Regions of the current end user. SECURITY DEFINER: reads user_scope without granting it.
CREATE FUNCTION security.my_regions() RETURNS SETOF text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, security AS $$
    SELECT region FROM security.user_scope WHERE username = security.current_app_user()
$$;

-- Region lookups used by row-level security policies on orders and order_items.
-- SECURITY DEFINER so policies can follow foreign keys without granting the base tables.
CREATE FUNCTION security.customer_region(customer_id integer) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, private AS $$
    SELECT region FROM private.customers WHERE id = customer_id
$$;

CREATE FUNCTION security.order_region(order_id integer) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, private AS $$
    SELECT c.region FROM private.orders o JOIN private.customers c ON c.id = o.customer_id
    WHERE o.id = order_id
$$;

-- The row-level security rule: unscoped roles see everything, scoped roles only their regions.
-- Runs as the caller (not SECURITY DEFINER) so is_row_scoped() sees the real role.
CREATE FUNCTION security.in_my_scope(row_region text) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT NOT security.is_row_scoped() OR row_region IN (SELECT security.my_regions())
$$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA security FROM PUBLIC;
REVOKE ALL ON SCHEMA security FROM PUBLIC;
