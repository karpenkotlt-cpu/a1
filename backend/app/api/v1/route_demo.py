from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import get_current_user
from app.db.models import User
from app.services.route_demo import (
    RouteDemoDTO,
    ShaftDemoDTO,
    shaft_demo,
    worm_route_demo,
)

router = APIRouter(prefix="/route-demo", tags=["route-demo"])


@router.get("/t1/1")
async def get_shaft_demo(
    user: Annotated[User, Depends(get_current_user)],
) -> ShaftDemoDTO:
    return shaft_demo()


@router.get("/worm/1")
async def get_worm_route_demo(
    user: Annotated[User, Depends(get_current_user)],
) -> RouteDemoDTO:
    return worm_route_demo()
