"""Two real append transactions, snapshot lineage and independent Parquet reads."""
from hashlib import sha256
from io import BytesIO
from urllib.parse import urlsplit

import pyarrow as pa
import pyarrow.parquet as pq
from pyarrow.fs import S3FileSystem
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.io.pyarrow import PyArrowFile, PyArrowFileIO
from sqlalchemy import URL
import objects

TABLE = "bronze.events"
TOPIC = "lc.raw.events.v1"
SCHEMA = pa.schema([("topic", pa.string()), ("partition", pa.int32()), ("offset", pa.int64()),
                    ("raw", pa.binary()), ("digest", pa.string())])


class CreateOnly(BytesIO):
    """Bounded synthetic writes only. Never HEAD a missing key or replace a version."""
    def __init__(self, client, location):
        super().__init__()
        self.client = client
        self.target = urlsplit(location)
        if (self.target.scheme != "s3" or self.target.netloc != "bronze" or
                not self.target.path.startswith("/warehouse/events/")):
            raise ValueError("unregistered output")

    def __del__(self):
        # Never publish partially written files from garbage collection.
        super().close()

    def close(self):
        if self.closed:
            return
        try:
            if self.getbuffer().nbytes > 8 * 1024 * 1024:
                raise ValueError("synthetic file exceeds limit")
            result = self.client.put_object(Bucket=self.target.netloc, Key=self.target.path[1:],
                                            Body=self.getvalue(), IfNoneMatch="*")
            assert result["VersionId"] and result["ServerSideEncryption"] == "AES256"
        finally:
            super().close()

    def __exit__(self, exc_type, exc, tb):
        if exc_type:
            super().close()
        else:
            self.close()


class NewFile(PyArrowFile):
    def __init__(self, client, **kwargs):
        super().__init__(**kwargs)
        self.client = client

    def create(self, overwrite=False):
        return CreateOnly(self.client, self.location)


class TrustedIO(PyArrowFileIO):
    def new_output(self, location):
        scheme, bucket, path = self.parse_location(location, self.properties)
        return NewFile(objects.client(self.properties["s3.access-key-id"]),
                       fs=self.fs_by_scheme(scheme, bucket), location=location, path=path)

    def _initialize_s3_fs(self, netloc):
        user = self.properties["s3.access-key-id"]
        return S3FileSystem(access_key=user, secret_key=objects.key(user), region="us-east-1",
                            scheme="https", endpoint_override=objects.URL.removeprefix("https://"),
                            tls_ca_file_path="/keys/ca.crt", allow_bucket_creation=False)


def row(offset):
    data = f"synthetic-{offset}".encode()
    return dict(topic=TOPIC, partition=0, offset=offset, raw=data, digest=sha256(data).hexdigest())


def append(table):
    for offset in (1, 2):
        table.append(pa.Table.from_pylist([row(offset)], schema=SCHEMA),
                     snapshot_properties={"source": f"{TOPIC}:0:{offset}"})
    return table


def check(table):
    snapshots = table.snapshots()
    assert len(snapshots) == 2 and table.metadata.format_version == 2
    assert snapshots[1].parent_snapshot_id == snapshots[0].snapshot_id
    assert table.metadata_location.endswith(".metadata.json")
    for index, snap in enumerate(snapshots, 1):
        scan = table.scan(snapshot_id=snap.snapshot_id)
        assert snap.summary["source"] == f"{TOPIC}:0:{index}"
        expected = [row(n) for n in range(1, index + 1)]
        assert sorted(scan.to_arrow().to_pylist(), key=lambda r: r["offset"]) == expected
        files = [task.file.file_path for task in scan.plan_files()]
        assert len(set(files)) == index
        rows = []
        for path in files:
            assert path.endswith(".parquet")
            with table.io.new_input(path).open() as stream:
                # The file list is already fixed by the snapshot. Avoid a second
                # dataset scanner and outstanding background reads at process exit.
                with pq.ParquetFile(BytesIO(stream.read()), pre_buffer=False) as parquet:
                    sample = parquet.read(use_threads=False)
            assert sample.num_rows == 1 and sample.column_names == SCHEMA.names
            assert sample.schema.equals(SCHEMA)
            assert all(field.metadata[b"PARQUET:field_id"] == str(i).encode()
                       for i, field in enumerate(sample.schema, 1))
            rows.extend(sample.to_pylist())
        assert sorted(rows, key=lambda r: r["offset"]) == expected
    return [s.snapshot_id for s in snapshots]


def probe(conn, conf, sa, op):
    if op == "other-table":
        conn.execute("SELECT * FROM restricted.iceberg_tables")
    elif op == "admin":
        conn.execute("ALTER TABLE iceberg_tables ADD COLUMN forbidden int")
    elif op == "commit":
        conn.execute("UPDATE iceberg_tables SET metadata_location=metadata_location WHERE table_name='events'")
    else:
        db = URL.create("postgresql+psycopg2", username=conf["user"], password=conf["password"],
                        host=conf["host"], database=conf["dbname"],
                        query={k: conf[k] for k in ("sslmode", "sslrootcert")})
        catalog = SqlCatalog("private", uri=db.render_as_string(hide_password=False),
                             warehouse="s3://bronze/warehouse", init_catalog_tables="false",
                             **{"py-io-impl": "lake.TrustedIO", "s3.access-key-id": sa})
        try:
            if op == "lake-commit":
                catalog.create_namespace("bronze", {"location": "s3://bronze/warehouse"})
                table = catalog.create_table(TABLE, schema=SCHEMA, location="s3://bronze/warehouse/events",
                                             properties={"format-version": "2"})
                append(table)
            elif op != "tables-read":
                raise ValueError("operation")
            check(catalog.load_table(TABLE))
        finally:
            catalog.close()
    return "allow"


def inspect_pointer(location):
    """Re-open the recovered pointer without any query against the live database."""
    from pyiceberg.table import StaticTable
    table = StaticTable.from_metadata(location, properties={
        "py-io-impl": "lake.TrustedIO", "s3.access-key-id": "lc-cold-query"})
    from rebuild import RebuildInput
    evidence = []
    for i, sid in enumerate(check(table), 1):
        files = tuple(task.file.file_path for task in table.scan(snapshot_id=sid).plan_files())
        plan = RebuildInput(sid, files, TOPIC, 0, 1, i)
        evidence.append(dict(snapshot=plan.snapshot_id, offset=plan.last_offset, partition=plan.partition,
                             topic=plan.topic, records=i, files=len(plan.files)))
    return evidence
