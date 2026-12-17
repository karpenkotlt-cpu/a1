import hashlib
import hmac
import json
from datetime import UTC, datetime

from app.core.config import settings
from app.domain.dto.calculation import CalculateRequestDTO
from app.domain.dto.recognition import PartRecognitionResult
from app.domain.dto.step_residual import (
    StepResidualApproval,
    StepResidualDecision,
    StepResidualReview,
)
from app.domain.engine.volume_guard import assess_volume_balance
from app.services.mesh_route import SuggestedRouteDTO


def _signature(decision: StepResidualDecision) -> str:
    payload = json.dumps(
        decision.model_dump(mode="json", exclude={"signature"}),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hmac.digest(
        settings.secret_key.encode(), b"step-residual-approval:v1\0" + payload, "sha256"
    ).hex()


def confirm_residual(
    fingerprint: str, evidence: str, author_id: int, author_name: str
) -> StepResidualApproval:
    decision = StepResidualDecision(
        fingerprint=fingerprint,
        evidence=evidence,
        approved_by_id=author_id,
        approved_by_name=author_name,
        approved_at=datetime.now(UTC),
    )
    return StepResidualApproval(**decision.model_dump(), signature=_signature(decision))


def residual_review(
    request: CalculateRequestDTO,
    recognition: PartRecognitionResult,
    route: SuggestedRouteDTO | None,
) -> StepResidualReview | None:
    balance = recognition.volume_balance
    if (
        recognition.source.format != "step"
        or route is None
        or balance is None
        or recognition.stock is None
    ):
        return None
    assessment = assess_volume_balance(
        balance.initial_removal_mm3,
        balance.accounted_removal_mm3,
        balance.unaccounted_residual_mm3,
    )
    if assessment.status != "technologist_confirmation_required":
        return None
    payload = {
        "version": 1,
        "source": recognition.source.model_dump(mode="json"),
        "stock": recognition.stock.model_dump(mode="json"),
        "route": route.model_dump(
            mode="json",
            exclude={
                "cut_ref": True,
                "mesh_sha256": True,
                "features": {"__all__": {"finish_area_mm2"}},
            },
        ),
        "balance": balance.model_dump(mode="json"),
        "material": request.material.model_dump(
            mode="json", exclude={"cost_per_kg", "scrap_price_per_kg"}
        ),
        "inputs": request.model_dump(
            mode="json",
            include={
                "model_stl_id",
                "material_id",
                "blank_strategy",
                "stock_assortment_id",
                "features",
                "surface_roughness_ra",
                "step_hole_review",
                "setup_reference",
                "route_declarations",
            },
        ),
    }
    fingerprint = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    approval = request.step_residual_approval
    decision = None
    if (
        approval is not None
        and approval.fingerprint == fingerprint
        and hmac.compare_digest(_signature(approval), approval.signature)
    ):
        decision = StepResidualDecision.model_validate(
            approval.model_dump(exclude={"signature"})
        )
    return StepResidualReview(fingerprint=fingerprint, decision=decision)
