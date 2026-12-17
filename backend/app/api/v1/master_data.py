from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status

from app.api.deps import get_current_user, get_uow, require_roles
from app.db.models import User
from app.domain.dto.master_data import (
    AuxiliaryOperationReadDTO,
    AuxiliaryOperationUpdateDTO,
    CapacityLoadCreateDTO,
    CapacityLoadReadDTO,
    CapacityLoadUpdateDTO,
    CoefficientReadDTO,
    CoefficientUpdateDTO,
    CooperationServiceCreateDTO,
    CooperationServiceReadDTO,
    CooperationServiceUpdateDTO,
    DrillingRateReadDTO,
    DrillingRateUpdateDTO,
    MeshOperationCreateDTO,
    NsiAuditRowDTO,
    OperationRateReadDTO,
    OperationRateUpdateDTO,
    OperationReadDTO,
    OperationUpdateDTO,
    WorkCenterCreateDTO,
    WorkCenterReadDTO,
    WorkCenterUpdateDTO,
)
from app.domain.dto.separate_cost import (
    CostPolicyDTO,
    CostPolicyVersionDTO,
    ShaftCostNormsDTO,
    ShaftCostNormsVersionDTO,
)
from app.domain.enums import UserRole
from app.repositories.uow import UnitOfWork
from app.services.cost_policy_service import CostPolicyService
from app.services.master_data_service import MasterDataService
from app.services.production_reference import T1PlanningPresetDTO, t1_planning_preset

router = APIRouter(tags=["master-data"])


@router.get("/production-reference/t1/2026/1")
async def get_t1_planning_preset(
    user: Annotated[User, Depends(get_current_user)],
) -> T1PlanningPresetDTO:
    return t1_planning_preset()


@router.get("/cost-policies")
async def list_cost_policies(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[CostPolicyVersionDTO]:
    return await CostPolicyService(uow).list_policies()


@router.post("/cost-policies", status_code=status.HTTP_201_CREATED)
async def publish_cost_policy(
    payload: CostPolicyDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> CostPolicyVersionDTO:
    return await CostPolicyService(uow).publish_policy(payload)


@router.get("/shaft-cost-norms/{route_key}")
async def get_shaft_cost_norms(
    route_key: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> ShaftCostNormsVersionDTO | None:
    return await CostPolicyService(uow).get_norms(route_key)


@router.post("/shaft-cost-norms", status_code=status.HTTP_201_CREATED)
async def publish_shaft_cost_norms(
    payload: ShaftCostNormsDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[
        User, Depends(require_roles(UserRole.TECHNOLOGIST, UserRole.ADMIN))
    ],
) -> ShaftCostNormsVersionDTO:
    try:
        return await CostPolicyService(uow).publish_norms(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/operations")
async def list_operations(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[OperationReadDTO]:
    return list(await MasterDataService(uow).list_operations())


@router.post("/operations", status_code=status.HTTP_201_CREATED)
async def create_mesh_operation(
    payload: MeshOperationCreateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> OperationReadDTO:
    try:
        operation = await MasterDataService(uow).create_mesh_operation(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if operation is None:
        raise HTTPException(status_code=409, detail="Операция уже существует.")
    return operation


@router.get("/nsi-audit")
async def list_nsi_audit(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
    limit: int = 50,
) -> list[NsiAuditRowDTO]:
    """Журнал изменений НСИ: кто/когда/что («честность», Этап 4)."""
    return list(await MasterDataService(uow).list_audit(limit=max(1, min(limit, 200))))


@router.patch("/operations/{operation_id}")
async def update_operation(
    operation_id: int,
    payload: OperationUpdateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> OperationReadDTO:
    operation = await MasterDataService(uow).update_operation(operation_id, payload)
    if operation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Операция не найдена",
        )
    return operation


@router.patch("/operation-rates/{rate_id}")
async def update_operation_rate(
    rate_id: int,
    payload: OperationRateUpdateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> OperationRateReadDTO:
    rate = await MasterDataService(uow).update_operation_rate(rate_id, payload)
    if rate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ставка производительности не найдена",
        )
    return rate


@router.get("/work-centers")
async def list_work_centers(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[WorkCenterReadDTO]:
    return list(await MasterDataService(uow).list_work_centers())


@router.post("/work-centers", status_code=status.HTTP_201_CREATED)
async def create_work_center(
    payload: WorkCenterCreateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> WorkCenterReadDTO:
    center = await MasterDataService(uow).create_work_center(payload)
    if center is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Код станка уже занят"
        )
    return center


@router.patch("/work-centers/{center_id}")
async def update_work_center(
    center_id: int,
    payload: WorkCenterUpdateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> WorkCenterReadDTO:
    center = await MasterDataService(uow).update_work_center(center_id, payload)
    if center is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Рабочий центр не найден",
        )
    return center


@router.delete("/work-centers/{center_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_work_center(
    center_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> None:
    if not await MasterDataService(uow).delete_work_center(center_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Рабочий центр не найден",
        )


@router.get("/coefficients")
async def list_coefficients(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[CoefficientReadDTO]:
    return list(await MasterDataService(uow).list_coefficients())


@router.patch("/coefficients/{coefficient_id}")
async def update_coefficient(
    coefficient_id: int,
    payload: CoefficientUpdateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> CoefficientReadDTO:
    coefficient = await MasterDataService(uow).update_coefficient(
        coefficient_id, payload
    )
    if coefficient is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Коэффициент не найден",
        )
    return coefficient


@router.get("/auxiliary-operations")
async def list_auxiliary_operations(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[AuxiliaryOperationReadDTO]:
    return list(await MasterDataService(uow).list_auxiliary_operations())


@router.patch("/auxiliary-operations/{operation_id}")
async def update_auxiliary_operation(
    operation_id: int,
    payload: AuxiliaryOperationUpdateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> AuxiliaryOperationReadDTO:
    operation = await MasterDataService(uow).update_auxiliary_operation(
        operation_id, payload
    )
    if operation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Вспомогательная операция не найдена",
        )
    return operation


@router.get("/drilling-rates")
async def list_drilling_rates(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[DrillingRateReadDTO]:
    return list(await MasterDataService(uow).list_drilling_rates())


@router.patch("/drilling-rates/{rate_id}")
async def update_drilling_rate(
    rate_id: int,
    payload: DrillingRateUpdateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> DrillingRateReadDTO:
    rate = await MasterDataService(uow).update_drilling_rate(rate_id, payload)
    if rate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Диапазон сверления не найден",
        )
    return rate


@router.get("/cooperation-services")
async def list_cooperation_services(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[CooperationServiceReadDTO]:
    return list(await MasterDataService(uow).list_cooperation_services())


@router.post("/cooperation-services", status_code=status.HTTP_201_CREATED)
async def create_cooperation_service(
    payload: CooperationServiceCreateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> CooperationServiceReadDTO:
    return await MasterDataService(uow).create_cooperation_service(payload)


@router.patch("/cooperation-services/{service_id}")
async def update_cooperation_service(
    service_id: int,
    payload: CooperationServiceUpdateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> CooperationServiceReadDTO:
    service = await MasterDataService(uow).update_cooperation_service(
        service_id, payload
    )
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Услуга кооперации не найдена",
        )
    return service


@router.delete(
    "/cooperation-services/{service_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_cooperation_service(
    service_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> None:
    deleted = await MasterDataService(uow).delete_cooperation_service(service_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Услуга кооперации не найдена",
        )


@router.get("/capacity")
async def list_capacity_loads(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[CapacityLoadReadDTO]:
    return list(await MasterDataService(uow).list_capacity_loads())


@router.post("/capacity", status_code=status.HTTP_201_CREATED)
async def create_capacity_load(
    payload: CapacityLoadCreateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> CapacityLoadReadDTO:
    row = await MasterDataService(uow).create_capacity_load(payload)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Группа уже заведена в APS-загрузке",
        )
    return row


@router.patch("/capacity/{load_id}")
async def update_capacity_load(
    load_id: int,
    payload: CapacityLoadUpdateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> CapacityLoadReadDTO:
    row = await MasterDataService(uow).update_capacity_load(load_id, payload)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Строка загрузки не найдена",
        )
    return row
