CREATE DATABASE private_hot;
CREATE DATABASE excluded;
CREATE TABLE excluded.sentinel (id UInt64) ENGINE=MergeTree ORDER BY id;
INSERT INTO excluded.sentinel VALUES (1);
CREATE TABLE private_hot.events
(
    day Date, stream UInt64, event UInt64, revision UInt64, value UInt64
)
ENGINE=ReplicatedReplacingMergeTree('/private/{shard}/events','{replica}',revision)
PARTITION BY toYYYYMM(day)
ORDER BY (stream, day, event)
TTL day + INTERVAL 30 DAY DELETE;
