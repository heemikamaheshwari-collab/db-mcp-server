-- Schemas
--   private   real tables. No application role may touch these directly (Phase 2).
--   app       views that application roles are allowed to use (Phase 2).
--   security  helper functions and the user -> region scope table (Phase 2).
--   audit     append-only audit tables (Phase 2).

CREATE SCHEMA private;
CREATE SCHEMA app;
CREATE SCHEMA security;
CREATE SCHEMA audit;

-- Nobody gets implicit rights through the public schema.
REVOKE ALL ON SCHEMA public FROM PUBLIC;
