# ADDED: Administrative registration is local only.
import asyncio

from app.core.config import Settings
from app.core.db import Database
from app.modules.auth.service import seed_admin


async def main() -> None:
    settings = Settings()
    db = Database(settings)
    try:
        print(await seed_admin(db, settings))
    finally:
        await db.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
