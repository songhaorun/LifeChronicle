CREATE ROLE control_owner NOLOGIN;
CREATE DATABASE control OWNER control_owner;
REVOKE ALL ON DATABASE control FROM PUBLIC;
GRANT CONNECT ON DATABASE control TO control_api;
\connect control
SET ROLE control_owner;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA state;
CREATE TABLE state.markers (id integer PRIMARY KEY);
CREATE TABLE state.synthetic (registry_id uuid PRIMARY KEY, revision bigint NOT NULL);
GRANT USAGE ON SCHEMA state TO control_api;
GRANT SELECT, INSERT, UPDATE ON state.markers, state.synthetic TO control_api;
