from typing import Literal

from pydantic import BaseModel

BillingPlanCode = Literal["trial", "estimate", "production"]


class BillingPlanDTO(BaseModel):
    code: BillingPlanCode
    name: str
    price_kopecks: int
    period_days: int | None
    quote_limit: int
    features: tuple[str, ...]


class BillingAccountDTO(BaseModel):
    plan_code: BillingPlanCode | None = None
    quotes_used: int = 0
