import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import get_settings
from app.db import Base

# Import semua model supaya terdaftar di metadata
from app.core.audit import models as _audit_models  # noqa: F401
from app.core.confirmations import models as _confirmations_models  # noqa: F401
from app.core.memory import models as _memory_models  # noqa: F401
from app.core.scheduler import models as _scheduler_models  # noqa: F401
from app.modules.finance import models as _finance_models  # noqa: F401
from app.modules.notes import models as _notes_models  # noqa: F401
from app.modules.reminders import models as _reminders_models  # noqa: F401

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _url() -> str:
    return get_settings().database_url


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def _do_run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(_url())
    async with engine.connect() as connection:
        await connection.run_sync(_do_run)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
