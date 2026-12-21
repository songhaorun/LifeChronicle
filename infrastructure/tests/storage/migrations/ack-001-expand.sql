CREATE ROLE ack_owner NOLOGIN;
CREATE DATABASE ack OWNER ack_owner;
REVOKE ALL ON DATABASE ack FROM PUBLIC;
GRANT CONNECT ON DATABASE ack TO ingestion;
\connect ack
SET ROLE ack_owner;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA state;
CREATE TABLE state.markers (id integer PRIMARY KEY);
CREATE TABLE state.synthetic (batch_id uuid NOT NULL, nonce uuid NOT NULL, digest bytea NOT NULL CHECK (octet_length(digest)=32), item integer NOT NULL, acknowledged boolean NOT NULL, PRIMARY KEY(batch_id, item));
GRANT USAGE ON SCHEMA state TO ingestion;
GRANT SELECT, INSERT, UPDATE ON state.markers, state.synthetic TO ingestion;
