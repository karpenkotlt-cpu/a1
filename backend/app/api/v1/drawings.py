import asyncio
from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Response,
    UploadFile,
    status,
)

from app.api.deps import get_current_user, get_uow, require_roles
from app.core.config import settings
from app.db.models import User
from app.domain.dto.drawing import (
    DrawingReadDTO,
    DrawingRecognitionDTO,
    DrawingRequirementsUpdateDTO,
)
from app.domain.enums import UserRole
from app.repositories.uow import UnitOfWork
from app.services.drawing_ocr import (
    DrawingOcrError,
    DrawingOcrTimeout,
    DrawingOcrUnavailable,
    recognize_drawing,
)
from app.services.drawing_service import (
    DrawingNotFound,
    DrawingRequirementsChanged,
    DrawingService,
    DrawingValidationError,
)

router = APIRouter(prefix="/drawings", tags=["drawings"])


@router.post("", status_code=status.HTTP_201_CREATED)
async def upload_drawing(
    file: Annotated[UploadFile, File(description="Чертёж в формате JPG или PNG")],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
) -> DrawingReadDTO:
    data = await file.read(settings.drawing_max_bytes + 1)
    if len(data) > settings.drawing_max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Размер чертежа превышает {settings.drawing_max_bytes:,} байт.",
        )
    try:
        return await DrawingService(uow).upload(user, file.filename or "", data)
    except DrawingValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{drawing_id}")
async def get_drawing(
    drawing_id: UUID,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> DrawingReadDTO:
    drawing = await uow.drawings.get_visible(drawing_id, user)
    if drawing is None:
        raise HTTPException(status_code=404, detail="Чертёж не найден.")
    return DrawingReadDTO.model_validate(drawing)


@router.get("/{drawing_id}/content")
async def get_drawing_content(
    drawing_id: UUID,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> Response:
    drawing = await uow.drawings.get_visible(drawing_id, user, with_content=True)
    if drawing is None:
        raise HTTPException(status_code=404, detail="Чертёж не найден.")
    filename = quote(drawing.filename, safe="")
    return Response(
        content=drawing.content,
        media_type=drawing.media_type,
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f"inline; filename*=UTF-8''{filename}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.patch("/{drawing_id}/requirements")
async def confirm_drawing_requirements(
    drawing_id: UUID,
    payload: DrawingRequirementsUpdateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[
        User, Depends(require_roles(UserRole.ADMIN, UserRole.TECHNOLOGIST))
    ],
) -> DrawingReadDTO:
    try:
        return await DrawingService(uow).confirm_requirements(drawing_id, user, payload)
    except DrawingNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DrawingRequirementsChanged as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{drawing_id}/recognize")
async def recognize_drawing_requirements(
    drawing_id: UUID,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[
        User, Depends(require_roles(UserRole.ADMIN, UserRole.TECHNOLOGIST))
    ],
) -> DrawingRecognitionDTO:
    drawing = await uow.drawings.get_visible(drawing_id, user, with_content=True)
    if drawing is None:
        raise HTTPException(status_code=404, detail="Чертёж не найден.")
    try:
        return await asyncio.to_thread(recognize_drawing, drawing.content)
    except DrawingOcrUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except DrawingOcrTimeout as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except DrawingOcrError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
