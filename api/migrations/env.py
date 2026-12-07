import os

from alembic import context
from dotenv import load_dotenv
from sqlalchemy import create_engine

import api.shared  # noqa: F401 - register shared tables for Alembic
import storage.models  # noqa: F401 - register memory/runtime tables
from api.db import Base
from storage.base import Base as SharedBase

config = context.config
load_dotenv()
url = os.getenv("DATABASE_URL", config.get_main_option("sqlalchemy.url"))
metadata = [Base.metadata, SharedBase.metadata]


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
