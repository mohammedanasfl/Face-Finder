"""Create an admin (organizer) account.

    make create-admin

There is no public sign-up: this command is the only way to create accounts.
The password is typed in hidden, never passed on the command line (where it
would end up in your shell history).
"""

import argparse
import asyncio
import getpass
import sys

from app.auth.service import create_admin
from app.common.errors import AppError
from app.database import SessionFactory, engine


def ask_for_details() -> tuple[str, str, str] | None:
    parser = argparse.ArgumentParser(description="Create a FaceFind admin account")
    parser.add_argument("--email", default=None)
    parser.add_argument("--name", default=None)
    args = parser.parse_args()

    email = args.email or input("Email: ")
    name = args.name or input("Full name: ")
    password = getpass.getpass("Password (at least 12 characters): ")
    if getpass.getpass("Repeat password: ") != password:
        print("Passwords do not match.")
        return None
    return email, name, password


async def save_admin(email: str, name: str, password: str) -> int:
    try:
        async with SessionFactory() as session:
            user = await create_admin(session, email, password, name)
            await session.commit()
    except AppError as exc:
        print(f"Could not create the account: {exc.detail}")
        return 1
    finally:
        await engine.dispose()

    print(f"Created admin {user.email}. Log in at /docs with the Authorize button.")
    return 0


if __name__ == "__main__":
    # Ask questions first (plain, blocking input), then do the async database work.
    details = ask_for_details()
    sys.exit(asyncio.run(save_admin(*details)) if details else 1)
