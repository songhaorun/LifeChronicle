"""Only a fixed Iceberg input descriptor crosses the future hot rebuild boundary."""
from dataclasses import dataclass


@dataclass(frozen=True)
class RebuildInput:
    snapshot_id: int
    files: tuple[str, ...]
    topic: str
    partition: int
    first_offset: int
    last_offset: int

    def __post_init__(self):
        if (self.snapshot_id <= 0 or not self.files or len(set(self.files)) != len(self.files)
                or self.topic != "lc.raw.events.v1" or self.partition < 0
                or not 0 <= self.first_offset <= self.last_offset):
            raise ValueError("invalid snapshot range")
        if any(not path.startswith("s3://bronze/warehouse/events/data/")
               or not path.endswith(".parquet") or ".." in path for path in self.files):
            raise ValueError("unregistered data file")
