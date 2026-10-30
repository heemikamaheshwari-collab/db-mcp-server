-- The app.* views: the only tables application roles can see.
--
-- Owned by app_view_owner, so they read private.* with its rights and the caller needs no
-- rights on private.*. current_user inside a view is still the caller, so masking and
-- row-level security (006) apply per caller. security_barrier stops the planner from
-- evaluating caller-supplied conditions before the security conditions.

GRANT USAGE ON SCHEMA private TO app_view_owner;
GRANT SELECT, INSERT, UPDATE, DELETE ON private.products, private.orders, private.order_items TO app_view_owner;
-- Column-level: even the view owner cannot read password_hash.
GRANT SELECT (id, name, email, phone, city, region, created_at) ON private.customers TO app_view_owner;

-- New customers created through the app get a locked password.
ALTER TABLE private.customers ALTER COLUMN password_hash SET DEFAULT '!locked';

CREATE VIEW app.customers WITH (security_barrier = true) AS
SELECT id,
       name,
       CASE WHEN security.is_unmasked() THEN email ELSE security.mask(email) END AS email,
       CASE WHEN security.is_unmasked() THEN phone ELSE security.mask(phone) END AS phone,
       city,
       region,
       created_at
FROM private.customers;            -- password_hash is not in the view at all

CREATE VIEW app.products    WITH (security_barrier = true) AS SELECT * FROM private.products;
CREATE VIEW app.orders      WITH (security_barrier = true) AS SELECT * FROM private.orders;
CREATE VIEW app.order_items WITH (security_barrier = true) AS SELECT * FROM private.order_items;

-- products/orders/order_items views are simple, so Postgres makes them writable
-- automatically. app.customers has computed (masked) columns, so writes go through
-- INSTEAD OF triggers. They run as the caller: only roles granted write rights on
-- app.customers AND matching column rights on private.customers (R__grants.sql) succeed,
-- and only unmasked roles, so a masked value can never be written back.
CREATE FUNCTION app.customers_write() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'DELETE' AND NOT security.is_unmasked() THEN
        RAISE EXCEPTION 'customers can only be changed by a role that sees unmasked values'
              USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        INSERT INTO private.customers (name, email, phone, city, region, created_at)
        VALUES (NEW.name, NEW.email, NEW.phone, NEW.city, NEW.region, coalesce(NEW.created_at, current_date))
        RETURNING id INTO NEW.id;
        RETURN NEW;
    ELSIF TG_OP = 'UPDATE' THEN
        IF NEW.id IS DISTINCT FROM OLD.id THEN
            RAISE EXCEPTION 'primary key cannot be changed' USING ERRCODE = 'insufficient_privilege';
        END IF;
        UPDATE private.customers
           SET name = NEW.name, email = NEW.email, phone = NEW.phone, city = NEW.city,
               region = NEW.region, created_at = NEW.created_at
         WHERE id = OLD.id;
        IF NOT FOUND THEN RETURN NULL; END IF;     -- 0 rows affected
        RETURN NEW;
    ELSE
        DELETE FROM private.customers WHERE id = OLD.id;
        IF NOT FOUND THEN RETURN NULL; END IF;
        RETURN OLD;
    END IF;
END $$;

CREATE TRIGGER customers_write INSTEAD OF INSERT OR UPDATE OR DELETE ON app.customers
FOR EACH ROW EXECUTE FUNCTION app.customers_write();

ALTER VIEW app.customers   OWNER TO app_view_owner;
ALTER VIEW app.products    OWNER TO app_view_owner;
ALTER VIEW app.orders      OWNER TO app_view_owner;
ALTER VIEW app.order_items OWNER TO app_view_owner;
REVOKE ALL ON FUNCTION app.customers_write() FROM PUBLIC;
