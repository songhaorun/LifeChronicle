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

from lake import CreateOnly
from unittest.mock import Mock
client = Mock()
client.put_object.return_value = {"VersionId": "test", "ServerSideEncryption": "AES256"}
with CreateOnly(client, "s3://bronze/warehouse/events/test") as output:
    output.write(b"synthetic")
client.put_object.assert_called_once_with(Bucket="bronze", Key="warehouse/events/test",
                                          Body=b"synthetic", IfNoneMatch="*")
