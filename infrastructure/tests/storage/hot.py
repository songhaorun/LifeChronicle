"""Only a ClickHouse 497 ACCESS_DENIED counts as a native ACL denial."""
from pathlib import Path
import ssl
import urllib.request
from urllib.error import HTTPError

INSERT = "INSERT INTO private_hot.events VALUES (today(),1,1,1,5),(today(),1,1,2,7)"
READ = "SELECT count(),sum(value) FROM private_hot.events FINAL"


def probe(sa, op):
    query = {"hot-insert": INSERT, "hot-read": READ, "ddl": "CREATE TABLE private_hot.bad (x UInt8) ENGINE=Memory",
             "other-db": "SELECT id FROM excluded.sentinel", "insert": INSERT, "select": READ}[op]
    headers = {"X-ClickHouse-User": sa.replace("-", "_"),
               "X-ClickHouse-Key": Path("/keys/login").read_text()}
    req = urllib.request.Request("https://private-hot.lc-storage.svc:9440/?wait_end_of_query=1",
                                 data=query.encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, context=ssl.create_default_context(cafile="/keys/ca.crt"),
                                    timeout=10) as response:
            body = response.read()
            assert body.strip() == (b"1\t7" if query == READ else b"")
    except HTTPError as error:
        body = error.read()
        if error.headers.get("X-ClickHouse-Exception-Code") == "497" and b"ACCESS_DENIED" in body:
            return "deny:ACCESS_DENIED_497"
        raise
    return "allow"
