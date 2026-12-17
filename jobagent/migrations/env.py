"""Alembic environment. The Store passes its own connection in, so migrations share its engine and URL."""
from alembic import context

from jobagent.store import meta

connection = context.config.attributes["connection"]
context.configure(connection=connection, target_metadata=meta, render_as_batch=True)
with context.begin_transaction():
    context.run_migrations()
