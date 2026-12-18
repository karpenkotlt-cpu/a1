from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.adem90.package import available_versions
from app.adem90.turning import TurningDataError
from app.api.deps import get_current_user, get_uow, require_roles
from app.db.models import User
from app.domain.dto.adem90 import (
    AdemAssortmentDTO,
    AdemBindingCreateDTO,
    AdemBindingDTO,
    AdemBlankCaseDTO,
    AdemBlankCaseRequestDTO,
    AdemCandidateDTO,
    AdemDecisionDTO,
    AdemImportResultDTO,
    AdemMachiningCaseDTO,
    AdemMachiningOptionsDTO,
    AdemMachiningRequestDTO,
    AdemPackageDTO,
    AdemPackageSummaryDTO,
    AdemPassportDTO,
    AdemPassportFormDTO,
    AdemProfileCutDTO,
    AdemProfileCutRequestDTO,
    AdemRowsDTO,
    AdemTableDTO,
    AdemTimeCaseDTO,
    AdemTimeCaseRequestDTO,
    AdemTimeOptionsDTO,
    AdemTimeOptionsRequestDTO,
    AdemTurningCaseDTO,
    AdemTurningCaseRequestDTO,
)
from app.domain.enums import UserRole
from app.repositories.uow import UnitOfWork
from app.services.adem90_bindings_service import AdemBindingError, AdemBindingService
from app.services.adem90_calc_service import AdemCalcService
from app.services.adem90_service import (
    Adem90Service,
    AdemFindingNotFoundError,
    AdemPackageError,
    AdemPackageImmutableError,
    AdemPackageIntegrityError,
    AdemPackageNotFoundError,
)

router = APIRouter(prefix="/adem90", tags=["adem90"])


def _http(error: AdemPackageError) -> HTTPException:
    if isinstance(error, AdemPackageIntegrityError):
        return HTTPException(status_code=422, detail=error.problems)
    if isinstance(error, AdemPackageNotFoundError):
        return HTTPException(status_code=404, detail=str(error))
    if isinstance(
        error, (AdemBindingError, AdemPackageImmutableError, AdemFindingNotFoundError)
    ):
        return HTTPException(status_code=409, detail=str(error))
    return HTTPException(status_code=400, detail=str(error))


@router.get("/versions")
async def list_versions(
    user: Annotated[User, Depends(get_current_user)],
) -> list[str]:
    return available_versions()


@router.get("/packages")
async def list_packages(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[AdemPackageSummaryDTO]:
    return await Adem90Service(uow).list_packages()


@router.get("/packages/current")
async def current_package(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> AdemPackageDTO:
    package = await Adem90Service(uow).current_package()
    if package is None:
        raise HTTPException(status_code=404, detail="Нет опубликованной версии пакета.")
    return package


@router.get("/packages/{package_id}")
async def get_package(
    package_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> AdemPackageDTO:
    package = await Adem90Service(uow).get_package(package_id)
    if package is None:
        raise HTTPException(status_code=404, detail="Версия пакета не найдена.")
    return package


@router.get("/packages/{package_id}/tables")
async def list_tables(
    package_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
    source: str | None = None,
) -> list[AdemTableDTO]:
    tables = await Adem90Service(uow).list_tables(package_id, source)
    if tables is None:
        raise HTTPException(status_code=404, detail="Версия пакета не найдена.")
    return tables


@router.get("/tables/{table_id}/rows")
async def table_rows(
    table_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=5000),
) -> AdemRowsDTO:
    rows = await Adem90Service(uow).table_rows(table_id, offset=offset, limit=limit)
    if rows is None:
        raise HTTPException(status_code=404, detail="Таблица пакета не найдена.")
    return rows


@router.post("/import", status_code=status.HTTP_201_CREATED)
async def import_package(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
    version: str = Query(min_length=1),
) -> AdemImportResultDTO:
    try:
        return await Adem90Service(uow).import_package(version, user)
    except AdemPackageError as exc:
        raise _http(exc) from exc


@router.patch("/packages/{package_id}/findings/{code}")
async def decide_finding(
    package_id: int,
    code: str,
    payload: AdemDecisionDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> AdemPackageDTO:
    try:
        return await Adem90Service(uow).decide(package_id, code, payload, user)
    except AdemPackageError as exc:
        raise _http(exc) from exc


@router.post("/packages/{package_id}/publish")
async def publish_package(
    package_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> AdemPackageDTO:
    try:
        return await Adem90Service(uow).publish(package_id, user)
    except AdemPackageError as exc:
        raise _http(exc) from exc


@router.delete("/packages/{package_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_package(
    package_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> None:
    try:
        deleted = await Adem90Service(uow).delete_package(package_id)
    except AdemPackageError as exc:
        raise _http(exc) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Версия пакета не найдена.")


# ---- справочники и паспорта: чтение опубликованной версии ----------------


@router.get("/forms")
async def passport_forms(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[AdemPassportFormDTO]:
    return await AdemBindingService(uow).forms()


@router.get("/passports")
async def list_passports(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
    kind: str = Query(min_length=1),
    q: str | None = None,
) -> list[AdemPassportDTO]:
    try:
        return await AdemBindingService(uow).passports(kind, q)
    except AdemPackageError as exc:
        raise _http(exc) from exc


@router.get("/bindings")
async def list_bindings(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
    entity: str | None = None,
    entity_id: int | None = None,
) -> list[AdemBindingDTO]:
    service = AdemBindingService(uow)
    package = await service._package()
    return [
        service._dto(binding, package)
        for binding in await uow.adem_bindings.list_all(entity, entity_id)
    ]


@router.get("/suggestions")
async def suggestions(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
    entity: str = Query(min_length=1),
    entity_id: int = Query(ge=1),
    broad: bool = False,
) -> list[AdemCandidateDTO]:
    try:
        return await AdemBindingService(uow).suggestions(entity, entity_id, broad=broad)
    except AdemPackageError as exc:
        raise _http(exc) from exc


@router.get("/materials/{material_id}/assortment")
async def material_assortment(
    material_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> AdemAssortmentDTO:
    assortment = await AdemBindingService(uow).assortment(material_id)
    if assortment is None:
        raise HTTPException(status_code=404, detail="Материал не найден.")
    return assortment


# ---- привязки: подтверждение и снятие ------------------------------------


@router.post("/bindings", status_code=status.HTTP_201_CREATED)
async def bind(
    payload: AdemBindingCreateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[
        User, Depends(require_roles(UserRole.ADMIN, UserRole.TECHNOLOGIST))
    ],
) -> AdemBindingDTO:
    try:
        return await AdemBindingService(uow).bind(payload, user)
    except AdemPackageError as exc:
        raise _http(exc) from exc


@router.delete("/bindings/{binding_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unbind(
    binding_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[
        User, Depends(require_roles(UserRole.ADMIN, UserRole.TECHNOLOGIST))
    ],
) -> None:
    if not await AdemBindingService(uow).unbind(binding_id):
        raise HTTPException(status_code=404, detail="Привязка не найдена.")


# ---- контрольные случаи ADEM ---------------------------------------------


@router.post("/calc/blank")
async def calc_blank(
    payload: AdemBlankCaseRequestDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> AdemBlankCaseDTO:
    """Заготовка из круглого проката: ADEM (00000341–00000343) против проекта."""
    try:
        return await AdemCalcService(uow).blank_case(payload)
    except AdemPackageError as exc:
        raise _http(exc) from exc


@router.post("/calc/turning")
async def calc_turning(
    payload: AdemTurningCaseRequestDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> AdemTurningCaseDTO:
    """Токарный переход: табличный и стандартный расчёт ADEM, To и паспорт."""
    try:
        return await AdemCalcService(uow).turning_case(payload)
    except AdemPackageError as exc:
        raise _http(exc) from exc
    except TurningDataError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/calc/machining")
async def calc_machining(
    payload: AdemMachiningRequestDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> AdemMachiningCaseDTO:
    """Фрезерование, сверление и наружное круглое шлифование."""
    try:
        return await AdemCalcService(uow).machining_case(payload)
    except AdemPackageError as exc:
        raise _http(exc) from exc


@router.get("/calc/machining/options")
async def machining_options(
    kind: Literal["drilling", "milling", "grinding"],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> AdemMachiningOptionsDTO:
    """Модели станков и группы материалов из таблиц выбранной обработки."""
    try:
        return await AdemCalcService(uow).machining_options(kind)
    except AdemPackageError as exc:
        raise _http(exc) from exc


@router.post("/calc/time")
async def calc_time(
    payload: AdemTimeCaseRequestDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> AdemTimeCaseDTO:
    """Пооперационные нормы ADEM для точения, фрезерования, сверления и шлифования."""
    try:
        return await AdemCalcService(uow).time_case(payload)
    except AdemPackageError as exc:
        raise _http(exc) from exc


@router.get("/calc/time/options")
async def time_options(
    payload: Annotated[AdemTimeOptionsRequestDTO, Query()],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> AdemTimeOptionsDTO:
    """Строки вспомогательных норм и наладки для выбранного станка."""
    try:
        return await AdemCalcService(uow).time_options(payload)
    except AdemPackageError as exc:
        raise _http(exc) from exc


@router.post("/calc/profile-cut")
async def calc_profile_cut(
    payload: AdemProfileCutRequestDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> AdemProfileCutDTO:
    """Раскрой круглого, квадратного и трубного проката по заданным размерам."""
    try:
        return await AdemCalcService(uow).profile_cut_case(payload)
    except AdemPackageError as exc:
        raise _http(exc) from exc
