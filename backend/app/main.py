from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1.router import api_router
from app.core.config import settings
from app.services.billing import BillingAccessError


async def billing_access_error(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_402_PAYMENT_REQUIRED, content={"detail": str(exc)}
    )


def create_app() -> FastAPI:
    application = FastAPI(title="Smart Quote & CAM-Costing System", version="0.1.0")
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(api_router, prefix="/api/v1")
    application.add_exception_handler(BillingAccessError, billing_access_error)
    return application


app = create_app()
