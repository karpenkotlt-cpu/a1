from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import Select, select, update
from sqlalchemy.orm import joinedload, selectinload

from app.db.models import Quote, QuoteFeedback
from app.repositories.base import Repository

_FEEDBACK_AUTHORS = (
    joinedload(QuoteFeedback.author),
    joinedload(QuoteFeedback.reply_author),
)


class QuoteRepository(Repository[Quote]):
    model = Quote

    async def list_all(self) -> Sequence[Quote]:
        result = await self.session.execute(
            select(Quote).options(selectinload(Quote.author)).order_by(Quote.id.desc())
        )
        return result.scalars().all()

    async def get_with_author(
        self, quote_id: int, *, for_update: bool = False
    ) -> Quote | None:
        query = (
            select(Quote)
            .options(selectinload(Quote.author), selectinload(Quote.drawing))
            .where(Quote.id == quote_id)
        )
        if for_update:
            query = query.with_for_update()
        result = await self.session.execute(query)
        return result.scalars().one_or_none()

    async def lock(self, quote_id: int) -> Quote | None:
        return await self.session.scalar(
            select(Quote).where(Quote.id == quote_id).with_for_update()
        )

    async def references_stl(self, stl_id: UUID) -> bool:
        result = await self.session.execute(
            select(Quote.id)
            .where(Quote.request_snapshot["model_stl_id"].as_string() == str(stl_id))
            .limit(1)
        )
        return result.scalar_one_or_none() is not None

    async def references_scad(self, code: str) -> bool:
        quote_id = await self.session.scalar(
            select(Quote.id)
            .where(Quote.request_snapshot["scad_code"].as_string() == code)
            .limit(1)
        )
        return quote_id is not None


class QuoteFeedbackRepository(Repository[QuoteFeedback]):
    model = QuoteFeedback

    async def list_for_quote(self, quote_id: int) -> Sequence[QuoteFeedback]:
        result = await self.session.scalars(
            select(QuoteFeedback)
            .options(*_FEEDBACK_AUTHORS)
            .where(QuoteFeedback.quote_id == quote_id)
            .order_by(QuoteFeedback.id.desc())
        )
        return result.all()

    async def get_submission(
        self, quote_id: int, author_id: int, submission_id: UUID
    ) -> QuoteFeedback | None:
        result = await self.session.scalars(
            select(QuoteFeedback)
            .options(*_FEEDBACK_AUTHORS)
            .where(
                QuoteFeedback.quote_id == quote_id,
                QuoteFeedback.author_id == author_id,
                QuoteFeedback.submission_id == submission_id,
            )
        )
        return result.one_or_none()

    @staticmethod
    def _support_feedback() -> Select[tuple[QuoteFeedback, str]]:
        return (
            select(QuoteFeedback, Quote.name)
            .join(Quote, Quote.id == QuoteFeedback.quote_id)
            .options(*_FEEDBACK_AUTHORS)
        )

    async def list_for_support(self) -> Sequence[tuple[QuoteFeedback, str]]:
        result = await self.session.execute(
            self._support_feedback().order_by(QuoteFeedback.id.desc())
        )
        return [(note, name) for note, name in result]

    async def get_for_review(
        self, feedback_id: int
    ) -> tuple[QuoteFeedback, str] | None:
        result = await self.session.execute(
            self._support_feedback()
            .where(QuoteFeedback.id == feedback_id)
            .execution_options(populate_existing=True)
        )
        row = result.one_or_none()
        return (row[0], row[1]) if row is not None else None

    async def save_review(
        self, feedback_id: int, expected_version: int, changes: dict[str, object]
    ) -> bool:
        updated = await self.session.scalar(
            update(QuoteFeedback)
            .where(
                QuoteFeedback.id == feedback_id,
                QuoteFeedback.review_version == expected_version,
            )
            .values(**changes, review_version=expected_version + 1)
            .returning(QuoteFeedback.id)
            .execution_options(synchronize_session=False)
        )
        return updated is not None
