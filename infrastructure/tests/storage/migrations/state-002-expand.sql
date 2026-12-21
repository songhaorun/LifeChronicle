BEGIN;
SET LOCAL ROLE :"owner";
ALTER TABLE state.markers ADD COLUMN generation integer;
CREATE TABLE state.audit (
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    actor name NOT NULL, action text NOT NULL, relation name NOT NULL
);
CREATE FUNCTION state.audit_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    INSERT INTO state.audit(actor, action, relation) VALUES (session_user, TG_OP, TG_TABLE_NAME);
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION state.audit_change() FROM PUBLIC;
CREATE TRIGGER changed AFTER INSERT OR UPDATE OR DELETE ON state.markers
FOR EACH STATEMENT EXECUTE FUNCTION state.audit_change();
CREATE TRIGGER changed AFTER INSERT OR UPDATE OR DELETE ON state.synthetic
FOR EACH STATEMENT EXECUTE FUNCTION state.audit_change();
COMMIT;
