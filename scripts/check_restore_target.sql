-- Input: psql variable expected_database (simple dedicated drill DB name).
-- Output: t only for a dedicated target with no detected application schema.
BEGIN TRANSACTION READ ONLY;
SELECT pg_catalog.current_database() = :'expected_database'
   AND pg_catalog.to_regnamespace('public') IS NOT NULL
   AND NOT EXISTS (
       SELECT 1
       FROM pg_catalog.pg_namespace
       WHERE nspname NOT IN ('pg_catalog', 'pg_toast', 'information_schema', 'public')
   )
   AND NOT EXISTS (
       SELECT 1
       FROM pg_catalog.pg_depend
       WHERE refclassid = 'pg_catalog.pg_namespace'::pg_catalog.regclass
         AND refobjid = pg_catalog.to_regnamespace('public')
   )
   AND NOT EXISTS (
       SELECT 1 FROM pg_catalog.pg_extension WHERE extname <> 'plpgsql'
   )
   AND NOT EXISTS (
       SELECT 1 FROM pg_catalog.pg_event_trigger
   )
   AND NOT EXISTS (
       SELECT 1 FROM pg_catalog.pg_publication
   )
   AND NOT EXISTS (
       SELECT 1 FROM pg_catalog.pg_largeobject_metadata
   );
ROLLBACK;
