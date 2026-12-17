from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_uow, require_roles
from app.db.models import User
from app.domain.dto.quote import QuoteFeedbackReviewDTO, SupportFeedbackDTO
from app.domain.enums import UserRole
from app.repositories.uow import UnitOfWork
from app.services.quote_service import QuoteFeedbackConflict, QuoteService

router = APIRouter(prefix="/support", tags=["support"])
SupportReviewer = Annotated[
    User, Depends(require_roles(UserRole.TECHNOLOGIST, UserRole.ADMIN))
]


@router.get("/feedback")
async def list_feedback(
    uow: Annotated[UnitOfWork, Depends(get_uow)], user: SupportReviewer
) -> list[SupportFeedbackDTO]:
    return await QuoteService(uow).list_support_feedback()


@router.patch("/feedback/{feedback_id}")
async def review_feedback(
    feedback_id: int,
    payload: QuoteFeedbackReviewDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: SupportReviewer,
) -> SupportFeedbackDTO:
    try:
        note = await QuoteService(uow).review_feedback(feedback_id, user, payload)
    except QuoteFeedbackConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if note is None:
        raise HTTPException(status_code=404, detail="Замечание не найдено.")
    return note
