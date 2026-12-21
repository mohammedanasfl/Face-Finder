-- Runs once, the first time the Postgres container starts with an empty volume.

-- Query statistics for performance tuning: SELECT * FROM pg_stat_statements;
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;

-- A separate database for the automated tests, so they never touch your dev data.
CREATE DATABASE facefind_test OWNER facefind;
