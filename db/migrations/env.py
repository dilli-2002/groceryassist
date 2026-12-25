"""Alembic runs this file for every command, to connect to the database."""

from alembic import context
from sqlalchemy import create_engine, make_url
from sqlalchemy.pool import NullPool

from groceryassist.config import Settings

if context.is_offline_mode():
    raise SystemExit("Migrations need a running database, so --sql is not supported.")

# Tests pass their own database here. Otherwise use the one in .env.
url = context.config.attributes.get("database_url") or str(Settings().database_url)
engine = create_engine(make_url(url).set(drivername="postgresql+psycopg"), poolclass=NullPool)

with engine.connect() as connection:
    context.configure(connection=connection)
    # One transaction, so a failed migration leaves nothing half done.
    with context.begin_transaction():
        context.run_migrations()
