from fastapi import APIRouter

from app.api.v1 import (
    adem90,
    auth,
    billing,
    cad,
    calculate,
    drawings,
    health,
    master_data,
    materials,
    quotes,
    resource_calendar,
    route_demo,
    scad,
    support,
    tool_baskets,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(billing.router)
api_router.include_router(materials.router)
api_router.include_router(calculate.router)
api_router.include_router(scad.router)
api_router.include_router(cad.router)
api_router.include_router(quotes.router)
api_router.include_router(support.router)
api_router.include_router(route_demo.router)
api_router.include_router(drawings.router)
api_router.include_router(tool_baskets.router)
api_router.include_router(tool_baskets.registry_router)
api_router.include_router(master_data.router)
api_router.include_router(resource_calendar.router)
api_router.include_router(adem90.router)
