"""Protocol-level checks run with the mounted application identity."""
from pathlib import Path
import psycopg


def settings(sa):
    db, user, endpoint = {
        "lc-control-api": ("control", "control_api", "control-pool"),
        "lc-ingestion": ("ack", "ingestion", "ack-pool"),
        "lc-lake-sink": ("catalog", "writer", "catalog-rw"),
        "lc-cold-query": ("catalog", "reader", "catalog-rw")}[sa]
    return dict(host=endpoint + ".lc-storage.svc", dbname=db, user=user, connect_timeout=6,
                password=Path("/keys/login").read_text(), sslmode="verify-full",
                sslrootcert="/keys/db.crt")


def probe(sa, endpoint, op):
    conf = settings(sa)
    try:
        with psycopg.connect(**conf) as conn:
            assert conn.pgconn.ssl_in_use
            if endpoint == "lc-catalog":
                import lake
                return lake.probe(conn, conf, sa, op)
            if op.endswith("-rw"):
                conn.execute("INSERT INTO state.markers(id) VALUES (1) ON CONFLICT DO NOTHING")
                assert conn.execute("SELECT id FROM state.markers WHERE id=1").fetchone() == (1,)
            elif op.endswith("-db"):
                with psycopg.connect(**dict(conf, dbname=op[:-3])) as cross:
                    cross.execute("SELECT * FROM state.markers")
            else:
                conn.execute({"ddl": "CREATE TABLE state.forbidden(i int)",
                              "admin": "CREATE ROLE forbidden"}[op])
            return "allow"
    except psycopg.errors.InsufficientPrivilege:
        return "deny:42501"
    except psycopg.OperationalError as exc:
        # libpq may discard the SQLSTATE during startup. Require the server's
        # database-specific CONNECT error, never a generic pooler failure.
        if op.endswith("-db") and f'permission denied for database "{op[:-3]}"' in str(exc):
            return "deny:42501"
        raise
