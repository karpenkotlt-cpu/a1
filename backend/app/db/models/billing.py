from sqlalchemy import CheckConstraint, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base


class BillingTrialUsage(Base):
    __tablename__ = "billing_trial_usage"
    __table_args__ = (
        CheckConstraint("quotes_used >= 0", name="ck_billing_trial_quotes_used"),
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    quotes_used: Mapped[int]
