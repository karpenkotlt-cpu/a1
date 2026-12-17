from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

Sha256 = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
ResidualEvidence = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
]


class StepResidualDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fingerprint: Sha256
    evidence: ResidualEvidence
    approved_by_id: int = Field(ge=1)
    approved_by_name: str
    approved_at: AwareDatetime


class StepResidualApproval(StepResidualDecision):
    signature: Sha256


class StepResidualReview(BaseModel):
    fingerprint: Sha256
    decision: StepResidualDecision | None = None
