-- Row-level security. Unscoped roles see every row; a role with row_scope (app_regional)
-- sees only rows in the regions listed for its end user in security.user_scope.
--
--   USING       which existing rows the caller can see, update or delete
--   WITH CHECK  what a new or changed row must satisfy (no moving rows out of scope)
--
-- FORCE applies the policies to the table owner too. (The migration account is a
-- superuser and always bypasses RLS; no door ever connects as it.)

ALTER TABLE private.customers   ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.customers   FORCE  ROW LEVEL SECURITY;
ALTER TABLE private.orders      ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.orders      FORCE  ROW LEVEL SECURITY;
ALTER TABLE private.order_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.order_items FORCE  ROW LEVEL SECURITY;

CREATE POLICY region_scope ON private.customers
    USING      (security.in_my_scope(region))
    WITH CHECK (security.in_my_scope(region));

CREATE POLICY region_scope ON private.orders
    USING      (security.in_my_scope(security.customer_region(customer_id)))
    WITH CHECK (security.in_my_scope(security.customer_region(customer_id)));

CREATE POLICY region_scope ON private.order_items
    USING      (security.in_my_scope(security.order_region(order_id)))
    WITH CHECK (security.in_my_scope(security.order_region(order_id)));

-- products are not regional, so no policy: every role with SELECT sees all products.
