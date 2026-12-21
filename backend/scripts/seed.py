"""Fill the local database with demo data:  make seed

Creates a demo admin and a published demo event, then prints how to use them.
Running it again does nothing if the demo admin already exists.
"""

import asyncio
import secrets

from sqlalchemy import select

from app.auth.models import User
from app.auth.service import create_admin
from app.config import get_settings
from app.database import SessionFactory, engine
from app.events.models import Event, EventStatus
from app.events.service import new_share_code

DEMO_EMAIL = "admin@example.com"


async def main() -> None:
    if get_settings().environment == "production":
        raise SystemExit("Refusing to seed demo data into production.")

    async with SessionFactory() as session:
        if await session.scalar(select(User).where(User.email == DEMO_EMAIL)):
            print(f"Demo data already exists (admin: {DEMO_EMAIL}). Nothing to do.")
            await engine.dispose()
            return

        password = secrets.token_urlsafe(12)
        admin = await create_admin(session, DEMO_EMAIL, password, "Demo Admin")
        event = Event(
            owner_id=admin.id,
            name="Demo wedding",
            share_code=new_share_code(),
            status=EventStatus.PUBLISHED,
        )
        session.add(event)
        await session.commit()
    await engine.dispose()

    print("Demo data created.")
    print(f"  Admin login:  {DEMO_EMAIL}")
    print(f"  Password:     {password}   (shown only once; run `make reset-db` to start over)")
    print(f"  Event:        {event.name}  (share code {event.share_code})")
    print("  API docs:     http://localhost:8000/docs")


if __name__ == "__main__":
    asyncio.run(main())
