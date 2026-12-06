import os
from alembic import context
from sqlalchemy import create_engine
from api.db import Base

config = context.config
url = os.getenv("DATABASE_URL", config.get_main_option("sqlalchemy.url"))
metadata = Base.metadata


def include_object(obj, name, type_, reflected, compare_to):
    # Development records are never migrated into the shared production database.
    return not (type_ == "table" and name == "interface_dev_records")


if context.is_offline_mode():
    context.configure(url=url, target_metadata=metadata, literal_binds=True, include_object=include_object)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(url)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=metadata, include_object=include_object)
        with context.begin_transaction():
            context.run_migrations()
