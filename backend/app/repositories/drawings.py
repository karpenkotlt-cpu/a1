from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import undefer

from app.db.models import DrawingDocument, Quote, User
from app.domain.enums import UserRole
from app.repositories.base import Repository


class DrawingRepository(Repository[DrawingDocument]):
    model = DrawingDocument

    async def get_visible(
        self,
        drawing_id: UUID,
        user: User,
        *,
        with_content: bool = False,
        for_update: bool = False,
    ) -> DrawingDocument | None:
        query = select(DrawingDocument).where(DrawingDocument.id == drawing_id)
        if user.role != UserRole.ADMIN:
            # Сохранённые КП доступны авторизованным сотрудникам.
            in_quote = select(Quote.id).where(Quote.drawing_id == drawing_id).exists()
            query = query.where(or_(DrawingDocument.author_id == user.id, in_quote))
        if with_content:
            query = query.options(undefer(DrawingDocument.content))
        if for_update:
            query = query.with_for_update()
        return await self.session.scalar(query)
