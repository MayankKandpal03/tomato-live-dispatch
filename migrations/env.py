# ADDED: Run the same migration against the CLI engine or a supplied test connection.
import asyncio

from alembic import context
from sqlalchemy import Connection

from app.core.config import Settings
from app.core.db import Base, Database
from app.modules.auth import models  # noqa: F401  # ADDED: register identity metadata.
from app.modules.dispatch import models as dispatch  # noqa: F401
from app.modules.memberships import models as memberships  # noqa: F401
from app.modules.orders import models as orders  # noqa: F401
from app.modules.payments import models as payments  # noqa: F401
from app.modules.restaurants import models as restaurants  # noqa: F401
from app.modules.reviews import models as reviews  # noqa: F401
from app.modules.support import models as support  # noqa: F401


def migrate(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        # FIXED: Serialize deploys before Alembic checks for its own version table.
        connection.exec_driver_sql("SET LOCAL statement_timeout = '60s'")
        connection.exec_driver_sql("SET LOCAL lock_timeout = '30s'")
        connection.exec_driver_sql(
            "SELECT pg_advisory_xact_lock(hashtext('tomato.alembic'), hashtext(current_schema()))"
        )
        context.run_migrations()


async def run() -> None:
    db = Database(Settings())
    try:
        async with db.engine.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await db.engine.dispose()


connection = context.config.attributes.get("connection")
if connection is None:
    asyncio.run(run())
else:
    migrate(connection)
