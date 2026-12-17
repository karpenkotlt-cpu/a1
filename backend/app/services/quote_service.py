import asyncio
import hashlib
import json
import re
from collections.abc import Sequence

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from app.db.models import Quote, QuoteFeedback, User
from app.db.models.base import utcnow
from app.domain.dto.calculation import (
    CalculateRequestDTO,
    CalculationReportDTO,
    CalculationResultDTO,
    MaterialInputDTO,
    T1Template,
    T2Template,
    T3Template,
)
from app.domain.dto.drawing import (
    DrawingMetadataDTO,
    DrawingReadDTO,
    DrawingRequirementsDTO,
)
from app.domain.dto.quote import (
    TURNED_TEMPLATES,
    AnalogueQueryDTO,
    AnalogueRowDTO,
    BaselineSnapshotDTO,
    QuoteCreateDTO,
    QuoteDecisionInputDTO,
    QuoteDetailDTO,
    QuoteFeedbackCreateDTO,
    QuoteFeedbackReadDTO,
    QuoteFeedbackReplyDTO,
    QuoteFeedbackReviewDTO,
    QuoteReadDTO,
    QuoteRecalculationDTO,
    QuoteReplayDTO,
    SupportFeedbackDTO,
)
from app.domain.dto.route import RouteDeclarations
from app.domain.engine.quote_decision import evaluate_quote
from app.repositories.uow import UnitOfWork
from app.services import model_pipeline
from app.services.billing import check_calculation_mode, record_new_quote
from app.services.calculation_service import CalculationDataError, CalculationService
from app.services.drawing_service import DrawingNotFound, DrawingRequirementsChanged
from app.services.pricing_snapshot import PricingSnapshot
from app.services.recommendations import drawing_roughness_recommendation
from app.services.step_tool_access import tool_access_assets


class QuotePermissionError(Exception):
    pass


class QuoteCalculationChanged(Exception):
    pass


class QuoteHasBooking(Exception):
    pass


class QuoteFeedbackConflict(Exception):
    pass


class QuoteFeedbackSectionUnavailable(Exception):
    pass


def _attach_drawing_review(
    request: CalculateRequestDTO,
    result: CalculationResultDTO,
    confirmed: DrawingRequirementsDTO | None,
) -> None:
    if confirmed and (review := drawing_roughness_recommendation(request, confirmed)):
        if result.report is None:
            result.report = CalculationReportDTO(schema_version=1)
        result.report.recommendations.append(review)


def _report_version(quote: Quote) -> str:
    version = quote.result_snapshot.get("calculation_version")
    if isinstance(version, str) and re.fullmatch(r"[0-9a-f]{64}", version):
        return version
    snapshots = {"request": quote.request_snapshot, "result": quote.result_snapshot}
    canonical = json.dumps(snapshots, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _to_feedback(feedback: QuoteFeedback) -> QuoteFeedbackReadDTO:
    reply = None
    if feedback.reply_message is not None and feedback.replied_at is not None:
        assert feedback.reply_author is not None
        reply = QuoteFeedbackReplyDTO(
            message=feedback.reply_message,
            author_email=feedback.reply_author.email,
            created_at=feedback.replied_at,
        )
    return QuoteFeedbackReadDTO(
        id=feedback.id,
        quote_id=feedback.quote_id,
        report_version=feedback.report_version,
        section=feedback.section,
        message=feedback.message,
        author_email=feedback.author.email,
        created_at=feedback.created_at,
        status=feedback.status,
        review_version=feedback.review_version,
        reply=reply,
    )


def _to_support_feedback(
    feedback: QuoteFeedback, quote_name: str
) -> SupportFeedbackDTO:
    return SupportFeedbackDTO(
        **_to_feedback(feedback).model_dump(), quote_name=quote_name
    )


def _replay_feedback(
    existing: QuoteFeedback, request: QuoteFeedbackCreateDTO
) -> QuoteFeedbackReadDTO:
    if (existing.report_version, existing.section, existing.message) != (
        request.report_version,
        request.section,
        request.message,
    ):
        raise QuoteFeedbackConflict(
            "Ключ отправки уже использован для другого замечания."
        )
    return _to_feedback(existing)


def _bbox_mm(request: CalculateRequestDTO) -> tuple[float, ...]:
    """Габарит аналога: токарные → (Ømax, длина), коробки → (L, W, H).

    MODEL-КП (без base_template) в поиске аналогов не участвует: у них
    нет аналитических габаритов шаблона — возвращаем пустой кортеж.
    """
    template = request.base_template
    if template is None:
        return ()
    if isinstance(template, T1Template):
        steps = [(s.diameter, s.length) for s in template.dimensions.steps]
    elif isinstance(template, T2Template):
        steps = [(s.diameter, s.length) for s in template.dimensions.outer_steps]
    elif isinstance(template, T3Template):
        return (template.dimensions.outer_diameter, template.dimensions.thickness)
    else:
        dims = template.dimensions
        return (dims.length, dims.width, dims.height)
    return (max(d for d, _ in steps), sum(length for _, length in steps))


def _parse_baseline(snapshot: object) -> BaselineSnapshotDTO | None:
    """Базовый вариант «что-если» из JSON-колонки; повреждённый/старый
    снапшот не должен рушить GET — молча возвращаем None."""
    if not snapshot:
        return None
    try:
        return BaselineSnapshotDTO.model_validate(snapshot)
    except ValidationError:
        return None


def _to_detail(quote: Quote) -> QuoteDetailDTO:
    request = CalculateRequestDTO.model_validate(quote.request_snapshot)
    result = CalculationResultDTO.model_validate(quote.result_snapshot)
    decision_inputs = QuoteDecisionInputDTO(
        target_price_per_unit=quote.target_price_per_unit, margin_pct=quote.margin_pct
    )
    drawing = None
    if quote.drawing is not None:
        drawing = DrawingReadDTO.model_validate(
            {
                **DrawingMetadataDTO.model_validate(quote.drawing).model_dump(),
                "confirmed_requirements": quote.drawing_requirements_snapshot,
            }
        )
    return QuoteDetailDTO(
        id=quote.id,
        name=quote.name,
        project_id=quote.project_id,
        batch_size=quote.batch_size,
        material_id=quote.material_id,
        price_per_part=quote.price_per_part,
        batch_total_price=quote.batch_total_price,
        author_email=quote.author.email,
        created_at=quote.created_at,
        status=quote.status,
        calculation_mode=request.calculation_mode,
        target_price_per_unit=quote.target_price_per_unit,
        margin_pct=quote.margin_pct,
        request=request,
        result=result,
        decision=evaluate_quote(request, result, decision_inputs, quote.status),
        baseline=_parse_baseline(quote.baseline_snapshot),
        route_declarations=(
            RouteDeclarations.model_validate(quote.route_declarations)
            if quote.route_declarations is not None
            else None
        ),
        drawing=drawing,
        report_version=_report_version(quote),
        rates_snapshot=quote.rates_snapshot,
    )


def _to_read(quote: Quote) -> QuoteReadDTO:
    return QuoteReadDTO(
        id=quote.id,
        name=quote.name,
        project_id=quote.project_id,
        batch_size=quote.batch_size,
        material_id=quote.material_id,
        price_per_part=quote.price_per_part,
        batch_total_price=quote.batch_total_price,
        author_email=quote.author.email,
        created_at=quote.created_at,
        status=quote.status,
        calculation_mode=(
            "separate"
            if quote.request_snapshot.get("calculation_mode") == "separate"
            else "integral"
        ),
        target_price_per_unit=quote.target_price_per_unit,
        margin_pct=quote.margin_pct,
    )


class QuoteService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def create(self, author: User, dto: QuoteCreateDTO) -> QuoteDetailDTO:
        check_calculation_mode(author, dto.request.calculation_mode)
        material_id = dto.request.material_id
        if (
            material_id is not None
            and dto.material_id is not None
            and material_id != dto.material_id
        ):
            raise CalculationDataError(
                "Сортамент и КП должны ссылаться на один материал."
            )
        drawing = None
        confirmed = None
        if dto.drawing_id is not None:
            drawing = await self._uow.drawings.get_visible(dto.drawing_id, author)
            if drawing is None:
                raise DrawingNotFound
            confirmed = DrawingReadDTO.model_validate(drawing).confirmed_requirements
            confirmed_version = confirmed.version if confirmed else None
            if (
                "expected_drawing_requirements_version" in dto.model_fields_set
                and confirmed_version != dto.expected_drawing_requirements_version
            ):
                raise DrawingRequirementsChanged
        result = await CalculationService(self._uow).calculate(dto.request)
        if (
            dto.status == "final" or dto.expected_calculation_version is not None
        ) and dto.expected_calculation_version != result.calculation_version:
            raise QuoteCalculationChanged(
                "Расчёт обновился. Проверьте цену и подтвердите сохранение."
            )
        if dto.status == "final" and (
            result.missing_normatives or result.price_per_part is None
        ):
            raise CalculationDataError(
                "Для итогового КП заполните нормативы или сохраните черновик. "
                + " ".join(result.missing_normatives)
            )
        if (
            dto.status == "final"
            and material_id is None
            and dto.request.material_override_reason is None
        ):
            raise CalculationDataError(
                "Для итогового КП выберите материал из НСИ или укажите причину "
                "ручного задания его свойств."
            )
        _attach_drawing_review(dto.request, result, confirmed)
        rates_snapshot = result.rates_snapshot
        assert rates_snapshot is not None
        if await self._uow.nsi_revision(lock=True) != rates_snapshot["nsi_revision"]:
            raise QuoteCalculationChanged(
                "НСИ обновилась. Проверьте цену и подтвердите сохранение."
            )
        await record_new_quote(self._uow.session, author)
        if dto.request.model_stl_id is not None:
            try:
                plan = dto.request.step_tool_access
                access_report = (
                    result.report.step_tool_access if result.report else None
                )
                if (
                    plan is not None
                    and access_report
                    and access_report.status == "clear"
                ):
                    assets = tool_access_assets(plan)
                    assets[dto.request.model_stl_id] = plan.mesh_sha256
                    for mesh_id, revision in assets.items():
                        await asyncio.to_thread(
                            model_pipeline.preserve_uploaded_stl, mesh_id, revision
                        )
                else:
                    await asyncio.to_thread(
                        model_pipeline.preserve_uploaded_stl, dto.request.model_stl_id
                    )
            except model_pipeline.ModelPipelineError as exc:
                raise CalculationDataError(str(exc)) from exc
        request_snapshot = dto.request.model_dump(mode="json")
        request_snapshot["material"] = rates_snapshot["effective_material"]
        separate = result.report.separate_cost if result.report is not None else None
        if separate is not None and separate.policy is not None:
            request_snapshot["cost_policy_version"] = separate.policy.version
        quote = Quote(
            name=dto.name,
            project_id=str(dto.request.project_id),
            author_id=author.id,
            material_id=material_id if material_id is not None else dto.material_id,
            batch_size=dto.request.batch_size,
            price_per_part=result.price_per_part,
            batch_total_price=result.batch_total_price,
            request_snapshot=request_snapshot,
            result_snapshot=result.model_dump(
                mode="json", exclude={"report"} if result.report is None else None
            ),
            status=dto.status,
            route_declarations=(
                dto.route_declarations.model_dump(mode="json")
                if dto.route_declarations is not None
                else None
            ),
            drawing_id=drawing.id if drawing is not None else None,
            drawing_requirements_snapshot=(
                drawing.confirmed_requirements if drawing is not None else None
            ),
            baseline_snapshot=(
                dto.baseline.model_dump(
                    mode="json",
                    exclude=(
                        {"result": {"report"}}
                        if dto.baseline.result.report is None
                        else None
                    ),
                )
                if dto.baseline
                else None
            ),
            # Этап 3: управленческие параметры + заморозка ставок расчёта
            target_price_per_unit=dto.target_price_per_unit,
            margin_pct=dto.margin_pct,
            rates_snapshot=rates_snapshot,
        )
        self._uow.quotes.add(quote)
        await self._uow.commit()
        fetched = await self._uow.quotes.get_with_author(quote.id)
        assert fetched is not None
        return _to_detail(fetched)

    async def list_all(self) -> Sequence[QuoteReadDTO]:
        return [_to_read(quote) for quote in await self._uow.quotes.list_all()]

    async def get(
        self, quote_id: int, *, for_update: bool = False
    ) -> QuoteDetailDTO | None:
        quote = await self._uow.quotes.get_with_author(quote_id, for_update=for_update)
        return None if quote is None else _to_detail(quote)

    async def recalculate(
        self, quote_id: int, actor: User
    ) -> QuoteRecalculationDTO | None:
        quote = await self._uow.quotes.get_with_author(quote_id)
        if quote is None:
            return None
        data = dict(quote.request_snapshot)
        if (
            data.get("material_id") is None
            and data.get("material_override_reason") is None
        ):
            data["material_id"] = quote.material_id
        if data.get("route_declarations") is None:
            data["route_declarations"] = quote.route_declarations
        if data.get("calculation_mode") == "separate":
            data["cost_policy_version"] = None
        try:
            request = CalculateRequestDTO.model_validate(data)
        except ValidationError as exc:
            raise CalculationDataError(
                "Параметры сохранённого КП не прошли проверку. "
                "Откройте расчёт в конструкторе и уточните исходные данные."
            ) from exc
        check_calculation_mode(actor, request.calculation_mode)
        result = await CalculationService(self._uow).calculate(request)
        assert result.rates_snapshot is not None
        request = request.model_copy(
            update={
                "material": MaterialInputDTO.model_validate(
                    result.rates_snapshot["effective_material"]
                ),
            }
        )
        if quote.drawing_requirements_snapshot is not None:
            _attach_drawing_review(
                request,
                result,
                DrawingRequirementsDTO.model_validate(
                    quote.drawing_requirements_snapshot
                ),
            )
        decision_inputs = QuoteDecisionInputDTO(
            target_price_per_unit=quote.target_price_per_unit,
            margin_pct=quote.margin_pct,
        )
        status = (
            "draft"
            if result.price_per_part is None or result.missing_normatives
            else quote.status
        )
        return QuoteRecalculationDTO(
            request=request,
            result=result,
            decision=evaluate_quote(request, result, decision_inputs, status),
        )

    async def replay(self, quote_id: int) -> QuoteReplayDTO | None:
        quote = await self._uow.quotes.get_with_author(quote_id)
        if quote is None:
            return None
        data = quote.rates_snapshot or {}
        revision = data.get("nsi_revision")
        nsi_revision = revision if isinstance(revision, int) else None
        try:
            snapshot = PricingSnapshot.model_validate(data.get("replay"))
        except ValidationError:
            return QuoteReplayDTO(status="unavailable", nsi_revision=nsi_revision)
        request = CalculateRequestDTO.model_validate(quote.request_snapshot)
        saved = CalculationResultDTO.model_validate(quote.result_snapshot)
        result = CalculationService(self._uow).replay(request, snapshot)
        fields = (
            "price_per_part",
            "batch_total_price",
            "floor_price_per_part",
            "production_cost_per_part",
            "production_cost_batch",
            "material_cost",
            "tool_cost",
            "cooperation_cost",
            "machine_time_min",
            "setup_time_min",
            "production_cycle_working_days",
        )
        matches = all(
            getattr(saved, field) == getattr(result, field) for field in fields
        )
        saved_load = saved.report.capacity_load if saved.report is not None else None
        replay_load = result.report.capacity_load if result.report is not None else None
        matches = matches and saved_load == replay_load
        if saved.report and saved.report.separate_cost:
            time_metadata = {
                "time": {"__all__": {"time_source", "cutting_minutes_per_part"}}
            }
            matches = (
                matches
                and result.report is not None
                and result.report.separate_cost is not None
                and saved.report.separate_cost.model_dump(exclude=time_metadata)
                == result.report.separate_cost.model_dump(exclude=time_metadata)
            )
        return QuoteReplayDTO(
            status="matches" if matches else "mismatch",
            nsi_revision=nsi_revision,
            price_per_part=result.price_per_part,
            batch_total_price=result.batch_total_price,
            production_cycle_working_days=result.production_cycle_working_days,
        )

    async def list_feedback(self, quote_id: int) -> list[QuoteFeedbackReadDTO] | None:
        if await self._uow.quotes.get(quote_id) is None:
            return None
        return [
            _to_feedback(row)
            for row in await self._uow.quote_feedback.list_for_quote(quote_id)
        ]

    async def list_support_feedback(self) -> list[SupportFeedbackDTO]:
        rows = await self._uow.quote_feedback.list_for_support()
        return [_to_support_feedback(note, quote_name) for note, quote_name in rows]

    async def review_feedback(
        self, feedback_id: int, reviewer: User, review: QuoteFeedbackReviewDTO
    ) -> SupportFeedbackDTO | None:
        repository = self._uow.quote_feedback
        found = await repository.get_for_review(feedback_id)
        if found is None:
            return None
        note, quote_name = found
        conflict = "Статус или ответ уже изменились. Обновите замечание."
        if note.review_version != review.expected_review_version:
            raise QuoteFeedbackConflict(conflict)

        changes: dict[str, object] = {}
        if review.status != note.status:
            changes["status"] = review.status
        if "reply" in review.model_fields_set and review.reply != note.reply_message:
            changes.update(
                reply_message=review.reply,
                reply_author_id=reviewer.id if review.reply is not None else None,
                replied_at=utcnow() if review.reply is not None else None,
            )
        if not changes:
            return _to_support_feedback(note, quote_name)
        if not await repository.save_review(
            feedback_id, review.expected_review_version, changes
        ):
            raise QuoteFeedbackConflict(conflict)
        updated = await repository.get_for_review(feedback_id)
        assert updated is not None
        result = _to_support_feedback(*updated)
        await self._uow.commit()
        return result

    async def add_feedback(
        self, quote_id: int, author: User, dto: QuoteFeedbackCreateDTO
    ) -> QuoteFeedbackReadDTO | None:
        quote = await self._uow.quotes.get(quote_id)
        if quote is None:
            return None
        repository = self._uow.quote_feedback
        key = (quote_id, author.id, dto.submission_id)
        if existing := await repository.get_submission(*key):
            return _replay_feedback(existing, dto)
        if dto.report_version != _report_version(quote):
            raise QuoteFeedbackConflict(
                "Версия отчёта изменилась. Откройте отчёт заново."
            )
        report = quote.result_snapshot.get("report")
        report_fields = {
            "route": ("stepped_shaft", "mesh_route"),
            "recommendations": ("recommendations",),
        }.get(dto.section, ())
        if (dto.section == "drawing" and quote.drawing_id is None) or (
            report_fields
            and not (
                isinstance(report, dict)
                and any(report.get(key) for key in report_fields)
            )
        ):
            raise QuoteFeedbackSectionUnavailable(
                "В сохранённом отчёте отсутствует этот раздел."
            )

        feedback = repository.add(
            QuoteFeedback(quote_id=quote_id, author=author, **dto.model_dump())
        )
        try:
            await self._uow.commit()
        except IntegrityError:
            await self._uow.session.rollback()
            if existing := await repository.get_submission(*key):
                return _replay_feedback(existing, dto)
            if await self._uow.quotes.get(quote_id) is None:
                return None
            raise
        return _to_feedback(feedback)

    async def delete(self, quote_id: int, user_id: int, is_admin: bool) -> bool | None:
        quote = await self._uow.quotes.lock(quote_id)
        if quote is None:
            return None
        if quote.author_id != user_id and not is_admin:
            raise QuotePermissionError
        booking = await self._uow.resource_calendar.get_booking(quote_id)
        if booking is not None:
            if booking.released_at is None:
                raise QuoteHasBooking("Перед удалением КП снимите бронь станков.")
            await self._uow.session.delete(booking)
            await self._uow.session.flush()
        await self._uow.quotes.delete(quote)
        await self._uow.commit()
        return True

    async def find_analogues(self, query: AnalogueQueryDTO) -> list[AnalogueRowDTO]:
        """Метод аналогов (Контур А): тот же шаблон + ISO, габарит в допуске.

        Отклонение = max по осям |аналог − запрос| / запрос × 100.
        Сортировка: ближе габарит → свежее КП.
        """
        query_dims = self._query_dims(query)
        quotes = await self._uow.quotes.list_all()
        scored: list[tuple[float, int, Quote]] = []
        for quote in quotes:
            if quote.status == "draft":
                continue
            try:
                request = CalculateRequestDTO.model_validate(quote.request_snapshot)
            except ValidationError:
                continue
            if request.base_template is None:
                continue  # MODEL-КП: нет template_type для фильтра аналогов
            if str(request.base_template.type) != query.template_type:
                continue
            if (
                query.iso_group is not None
                and request.material.iso_group != query.iso_group
            ):
                continue
            dims = _bbox_mm(request)
            if len(dims) != len(query_dims):
                continue
            deviation = max(
                abs(have - want) / want * 100.0
                for have, want in zip(dims, query_dims, strict=True)
            )
            if deviation <= query.tolerance_percent:
                scored.append((deviation, -quote.id, quote))
        scored.sort(key=lambda item: (item[0], item[1]))
        return [
            AnalogueRowDTO(
                quote_id=quote.id,
                name=quote.name,
                batch_size=quote.batch_size,
                price_per_part=quote.price_per_part,
                author_email=quote.author.email,
                created_at=quote.created_at,
                deviation_percent=round(deviation, 1),
            )
            for deviation, _, quote in scored[: query.limit]
            if quote.price_per_part is not None
        ]

    @staticmethod
    def _query_dims(query: AnalogueQueryDTO) -> tuple[float, ...]:
        if query.template_type in TURNED_TEMPLATES:
            if query.d_max_mm is None or query.length_mm is None:
                raise ValueError("Для токарных шаблонов укажите d_max_mm и length_mm")
            return (query.d_max_mm, query.length_mm)
        if query.length_mm is None or query.width_mm is None or query.height_mm is None:
            raise ValueError("Для T4/T5 укажите length_mm, width_mm, height_mm")
        return (query.length_mm, query.width_mm, query.height_mm)
