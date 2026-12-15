-- RBAC inside PostgreSQL, shown without any application code.
-- Run:  make rbac-demo
--
-- Connects as svc_gateway (the login both doors use), then switches role per section
-- exactly like the API and MCP server do. Every section ends in ROLLBACK: nothing changes.
-- Errors are expected: they are the database refusing.

\set ON_ERROR_ROLLBACK on
\pset footer off
\set QUIET on

\echo
\echo '================ 0. The gateway login on its own has NO rights ================'
SELECT current_user AS logged_in_as;
SELECT count(*) FROM app.orders;                          -- refused
SELECT count(*) FROM private.customers;                   -- refused

\echo
\echo '================ 1. priya  (role app_viewer) ================'
BEGIN;
SET LOCAL ROLE app_viewer;
SELECT set_config('app.user', 'priya', true) AS acting_as;
\echo '-- reads work, but email and phone are masked by the view:'
SELECT id, name, email, phone, region FROM customers ORDER BY id LIMIT 3;
\echo '-- password_hash does not exist for this role:'
SELECT password_hash FROM customers LIMIT 1;
\echo '-- the real table is closed:'
SELECT email FROM private.customers LIMIT 1;
\echo '-- writes are refused:'
UPDATE orders SET status = 'shipped' WHERE id = 9;
ROLLBACK;

\echo
\echo '================ 2. rahul  (role app_editor) ================'
BEGIN;
SET LOCAL ROLE app_editor;
SELECT set_config('app.user', 'rahul', true) AS acting_as;
\echo '-- may update orders (row changed, shown below; rolled back at the end):'
UPDATE orders SET status = 'shipped' WHERE id = 9 RETURNING id, status;
\echo '-- may NOT delete orders:'
DELETE FROM orders WHERE id = 9;
\echo '-- may NOT change customers:'
UPDATE customers SET city = 'Pune' WHERE id = 1;
ROLLBACK;

\echo
\echo '================ 3. arjun  (role app_regional, region South) ================'
BEGIN;
SET LOCAL ROLE app_regional;
SELECT set_config('app.user', 'arjun', true) AS acting_as;
\echo '-- row-level security: only South customers exist for arjun:'
SELECT region, count(*) AS customers FROM customers GROUP BY region;
\echo '-- order 14 belongs to a North customer, so it is invisible:'
SELECT id, status FROM orders WHERE id = 14;
\echo '-- ...and cannot be updated (no row changed):'
UPDATE orders SET status = 'shipped' WHERE id = 14 RETURNING id, status;
\echo '-- moving a South order (21) to a North customer (1) is refused:'
UPDATE orders SET customer_id = 1 WHERE id = 21;
ROLLBACK;

\echo
\echo '================ 4. meera  (role app_admin) ================'
BEGIN;
SET LOCAL ROLE app_admin;
SELECT set_config('app.user', 'meera', true) AS acting_as;
\echo '-- admin sees real values and every region:'
SELECT id, name, email, phone, region FROM customers ORDER BY id LIMIT 3;
\echo '-- but password_hash is still unreachable:'
SELECT password_hash FROM private.customers LIMIT 1;
\echo '-- a change is recorded by a trigger, with user and role:'
UPDATE products SET stock = stock + 1 WHERE id = 10;
SELECT app_user, db_role, table_name, operation, row_id,
       old_data->>'stock' AS stock_before, new_data->>'stock' AS stock_after
FROM audit_changes ORDER BY id DESC LIMIT 1;
\echo '-- even the admin cannot edit or delete the audit log:'
DELETE FROM audit_changes;
ROLLBACK;

\echo
\echo '================ 5. How it is configured ================'
\echo '-- table privileges per role (r=SELECT a=INSERT w=UPDATE d=DELETE), generated from policy.yaml:'
\dp app.*
\echo '-- row-level security policies:'
SELECT tablename, policyname, qual AS rows_visible_when FROM pg_policies WHERE schemaname = 'private';
