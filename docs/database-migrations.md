# Database Migrations

- `schema_migrations` tracks applied database schema versions (`DB_SCHEMA_VERSION = 3`).
- Fresh databases initialize directly at version 3.
- Legacy v0.1.0 databases (`runs` without `schema_migrations`) and v0.2.0 databases (`version = 2`) are migrated transactionally inside `BEGIN IMMEDIATE` using `_exec_ddl`, preserving all existing runs, attempts, events, artifacts, leases, and provenance.
- Future schema versions (`> 3`) and missing required tables fail closed with `MigrationError`.
- **Test Evidence**: `tests/test_migrations.py`, `tests/test_stress_and_model.py::test_v2_to_v3_migration_preserves_leases_and_epochs`, `tests/test_multiprocess.py::test_concurrent_multiprocess_startup_migration`.
