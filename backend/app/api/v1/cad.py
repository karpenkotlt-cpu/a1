import asyncio
import base64
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.deps import get_uow, require_roles
from app.api.v1.scad import RestoredStlResponse, ScadPreviewRequest, stl_metadata
from app.db.models.user import User
from app.domain.dto.route import RouteDeclarations
from app.domain.enums import UserRole
from app.repositories.uow import UnitOfWork
from app.services import scad_compiler, solidcraft
from app.services.scad_commands import UnsupportedScad

router = APIRouter(prefix="/cad", tags=["cad"])

CadUser = Annotated[
    User,
    Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
]
Uow = Annotated[UnitOfWork, Depends(get_uow)]


class RevisionId(BaseModel):
    id: UUID


class RevisionRead(RevisionId):
    document: str
    origin: solidcraft.CadOrigin
    source_scad: str | None
    version: str


class PublishRequest(BaseModel):
    document: str = Field(min_length=1)
    parent_id: UUID | None = None
    route_declarations: RouteDeclarations | None = None


def _service_error(exc: Exception) -> HTTPException:
    unavailable = isinstance(exc, solidcraft.SolidCraftUnavailable)
    return HTTPException(
        status_code=(
            status.HTTP_503_SERVICE_UNAVAILABLE
            if unavailable
            else status.HTTP_422_UNPROCESSABLE_ENTITY
        ),
        detail=str(exc),
    )


async def _read_revision(
    revision_id: UUID, user: User, uow: UnitOfWork
) -> solidcraft.Revision:
    try:
        revision = await asyncio.to_thread(solidcraft.load_revision, revision_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Версия CAD не найдена.") from exc
    # Черновик доступен владельцу. Версию в КП читают участники журнала расчётов.
    if revision.owner_id != user.id and not await uow.quotes.references_stl(
        revision_id
    ):
        raise HTTPException(status_code=404, detail="Версия CAD не найдена.")
    return revision


@router.post("/from-scad", status_code=status.HTTP_201_CREATED)
async def import_scad(payload: ScadPreviewRequest, user: CadUser) -> RevisionId:
    try:
        revision = await asyncio.to_thread(
            solidcraft.import_scad_source,
            payload.scad_code,
            user.id,
            payload.route_declarations,
        )
    except (
        UnsupportedScad,
        scad_compiler.ScadCompileError,
        solidcraft.SolidCraftError,
    ) as exc:
        raise _service_error(exc) from exc
    return RevisionId(id=revision.id)


@router.get("/revisions/{revision_id}")
async def get_revision(revision_id: UUID, user: CadUser, uow: Uow) -> RevisionRead:
    revision = await _read_revision(revision_id, user, uow)
    return RevisionRead(
        id=revision.id,
        document=revision.document,
        origin=revision.origin,
        source_scad=revision.source_scad,
        version=revision.version,
    )


@router.post("/revisions", status_code=status.HTTP_201_CREATED)
async def publish(
    payload: PublishRequest, user: CadUser, uow: Uow
) -> RestoredStlResponse:
    parent = None
    if payload.parent_id is not None:
        parent = await _read_revision(payload.parent_id, user, uow)
    try:
        built = await asyncio.to_thread(
            solidcraft.publish,
            payload.document,
            user.id,
            parent,
            payload.route_declarations,
        )
    except solidcraft.SolidCraftError as exc:
        raise _service_error(exc) from exc
    metadata = await stl_metadata(
        built.revision.id,
        built.stl,
        built.mesh,
        uow,
        built.revision.route_declarations,
        cad_revision_id=built.revision.id,
        source_unchanged=built.revision.source_unchanged,
        prismatic_hints=solidcraft.prismatic_axes(built.revision),
    )
    return RestoredStlResponse(
        **metadata.model_dump(),
        stl_base64=base64.b64encode(built.stl).decode("ascii"),
    )
