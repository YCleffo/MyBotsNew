# ADR 0001 — PostgreSQL 18 as durable source of truth

**Status:** Accepted

Use PostgreSQL 18+, SQLAlchemy 2 async, asyncpg, and Alembic. Application startup never mutates schema. All DDL is owned by migrations. PostgreSQL will also back the first durable job engine, avoiding an unnecessary Redis/RabbitMQ dependency.
