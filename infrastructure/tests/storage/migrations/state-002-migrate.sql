BEGIN;
SET LOCAL ROLE :"owner";
ALTER TABLE state.markers ALTER COLUMN generation SET DEFAULT 1;
UPDATE state.markers SET generation=1 WHERE generation IS NULL;
COMMIT;
