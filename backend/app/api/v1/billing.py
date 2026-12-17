from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.models import User
from app.db.session import get_session
from app.domain.dto.billing import BillingAccountDTO, BillingPlanDTO
from app.services.billing import BILLING_PLANS, read_billing_account

router = APIRouter(prefix="/billing", tags=["billing"])


@router.get("/plans")
async def list_plans() -> tuple[BillingPlanDTO, ...]:
    return BILLING_PLANS


@router.get("/me")
async def read_account(
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> BillingAccountDTO:
    response.headers["Cache-Control"] = "no-store"
    return await read_billing_account(session, user)
