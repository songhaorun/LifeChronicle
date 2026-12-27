REVOKE ALL ON DATABASE catalog FROM PUBLIC;
GRANT CONNECT ON DATABASE catalog TO writer, reader;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
SET ROLE catalog_owner;
CREATE SCHEMA bronze;
CREATE SCHEMA restricted;
SET search_path=bronze;
CREATE TABLE iceberg_tables (
 catalog_name varchar(255), table_namespace varchar(255), table_name varchar(255),
 metadata_location varchar(1000), previous_metadata_location varchar(1000),
 iceberg_type varchar(5), PRIMARY KEY(catalog_name,table_namespace,table_name),
 CHECK(catalog_name='private' AND table_namespace='bronze' AND table_name='events'),
 CHECK(metadata_location LIKE 's3://bronze/warehouse/events/metadata/%')
);
CREATE TABLE iceberg_namespace_properties (
 catalog_name varchar(255), namespace varchar(255), property_key varchar(255), property_value varchar(1000),
 PRIMARY KEY(catalog_name,namespace,property_key), CHECK(catalog_name='private' AND namespace='bronze')
);
CREATE TABLE restricted.iceberg_tables (LIKE iceberg_tables);
INSERT INTO restricted.iceberg_tables(catalog_name,table_namespace,table_name) VALUES ('private','restricted','private_events');
GRANT USAGE ON SCHEMA bronze TO reader, writer;
GRANT SELECT ON ALL TABLES IN SCHEMA bronze TO reader, writer;
GRANT INSERT ON ALL TABLES IN SCHEMA bronze TO writer;
GRANT UPDATE(metadata_location,previous_metadata_location) ON iceberg_tables TO writer;
RESET ROLE;
ALTER ROLE reader IN DATABASE catalog SET search_path=bronze;
ALTER ROLE writer IN DATABASE catalog SET search_path=bronze;
