import asyncio
from pathlib import Path

import pytest
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.db.models import Base, BillingTrialUsage, User
from app.domain.enums import UserRole
from app.services.billing import TRIAL_PLAN, BillingAccessError, record_new_quote


def test_trial_quota_rolls_back_and_serializes_saves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "billing_pilot_user_ids", {1})

    async def verify() -> None:
        engine = create_async_engine(
            URL.create("sqlite+aiosqlite", database=str(tmp_path / "billing.sqlite3"))
        )
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            user = User(
                id=1,
                email="billing-pilot@example.com",
                password_hash="unused",
                role=UserRole.MANAGER,
            )
            async with factory() as session:
                session.add(user)
                await session.flush()
                for _ in range(TRIAL_PLAN.quote_limit - 1):
                    await record_new_quote(session, user)
                await session.commit()

            async with factory() as session:
                await record_new_quote(session, user)
                await session.rollback()

            async def save() -> bool:
                async with factory() as session:
                    try:
                        await record_new_quote(session, user)
                    except BillingAccessError:
                        return False
                    await session.commit()
                    return True

            assert sorted(await asyncio.gather(save(), save())) == [False, True]
            async with factory() as session:
                usage = await session.get(BillingTrialUsage, user.id)
                assert usage is not None and usage.quotes_used == TRIAL_PLAN.quote_limit
        finally:
            await engine.dispose()

    asyncio.run(verify())
