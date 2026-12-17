import asyncio
import sys

from sqlalchemy import select

from app.core.security import hash_password
from app.db.models import User
from app.db.session import session_factory
from app.domain.enums import UserRole


async def main() -> None:
    if len(sys.argv) != 4:
        raise SystemExit("Usage: python -m scripts.create_user EMAIL PASSWORD ROLE")
    email, password, role = sys.argv[1], sys.argv[2], sys.argv[3]
    async with session_factory() as session:
        existing = await session.scalar(select(User).where(User.email == email))
        if existing is not None:
            print(f"User {email} already exists with role {existing.role}, skipped")
            return
        session.add(
            User(
                email=email,
                full_name=email,
                password_hash=hash_password(password),
                role=UserRole(role),
            )
        )
        await session.commit()
    print(f"User {email} created with role {role}")


if __name__ == "__main__":
    asyncio.run(main())
