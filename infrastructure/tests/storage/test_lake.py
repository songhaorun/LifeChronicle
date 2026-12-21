"""Offline client compatibility only. The cluster test uses PostgreSQL and HTTPS S3."""
from pathlib import Path
from tempfile import TemporaryDirectory
from pyiceberg.catalog.sql import SqlCatalog
from lake import TABLE, SCHEMA, append, check

with TemporaryDirectory() as temp:
    catalog = SqlCatalog("private", uri="sqlite://", warehouse=Path(temp).as_uri())
    catalog.create_namespace("bronze")
    append(catalog.create_table(TABLE, schema=SCHEMA, properties={"format-version": "2"}))
    ids = check(catalog.load_table(TABLE))
    print("Offline client only, verified snapshots", ids)
