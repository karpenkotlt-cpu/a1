from sqlalchemy import JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base, TimestampMixin


class CostPolicy(Base, TimestampMixin):
    __tablename__ = "cost_policies"

    id: Mapped[int] = mapped_column(primary_key=True)
    settings: Mapped[dict[str, object]] = mapped_column(JSON)


class ShaftCostNorms(Base, TimestampMixin):
    __tablename__ = "shaft_cost_norms"

    id: Mapped[int] = mapped_column(primary_key=True)
    route_key: Mapped[str] = mapped_column(String(64), index=True)
    settings: Mapped[dict[str, object]] = mapped_column(JSON)
